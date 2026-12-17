"""mememo command line."""

import argparse
import contextlib
import filecmp
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time

from . import __version__, binding, capture, index, live, notes, search, store, vectors


def _lane(arg):
    return store.GLOBAL if arg in (None, "global") else store.lane_for(os.getcwd()) if arg == "here" else arg


def _check_refs(con, refs):
    for ref in refs:
        what = "card_id=?" if ref.startswith("m-") else "path=? and card_id is null"
        if not con.execute(f"select 1 from chunks where {what}", (ref,)).fetchone():
            sys.exit(
                f"mememo: nothing to supersede at {ref!r}: use a card id (m-...), or the path of a file with prose"
            )


def _older_versions(con, cid, claim):
    """Live notes that share most of the claim's words, so a forgotten --supersedes is noticed while it is cheap."""
    ts = search.terms(claim)
    out = {}
    for h in search.search(con, claim, k=12, state=False, skip=cid, semantic=False):
        if h["type"] == "project" and search._matched(ts, h["claim"]) * 2 >= len(ts) > 1:
            out.setdefault(h["card_id"] or h["path"], h)
    return list(out.items())[:3]


def cmd_add(a):
    body = sys.stdin.read() if a.body == "-" else a.body or ""
    refs = store.refs(a.supersedes)
    check = refs or (store.slot(a.keys) and not a.no_supersede)

    def save(slot):
        same = []
        if refs or slot:
            try:
                con = index.connect()
                index.sweep(con)
                _check_refs(con, refs)
                if slot:
                    same = [x for x in index.same_slot(con, _lane(a.lane), a.type, a.keys) if x[0] not in refs]
            except sqlite3.Error as e:  # saving the note matters more than checking the link
                print(f"mememo: could not check older versions ({e})", file=sys.stderr)
        # Only a card with nothing beyond its claim goes unasked, and never a rule: the rest is the agent's call.
        auto = [x for x in same if x[3] and a.type not in search._RULES]
        old = ", ".join(refs + [x[0] for x in auto])
        return *store.add_card(_lane(a.lane), a.topic, a.type, a.claim, body, old, a.src, keys=a.keys), same, auto

    try:
        if check:  # the slow part, before the lock: the sweep under it only reads what changed since
            index.sweep()
    except sqlite3.Error:
        pass
    with contextlib.ExitStack() as held:
        slot = check and not a.no_supersede
        if check:
            try:
                held.enter_context(store._locked(store.adding()))  # the next add sees this card before its own check
            except TimeoutError as e:  # another add holds the lock: the note matters more than the same-slot check
                print(
                    f"mememo: not checked for a live card with the same keys, which may stay live ({e})",
                    file=sys.stderr,
                )
                slot = False
        try:
            cid, path, same, auto = save(slot)
        except (ValueError, TimeoutError) as e:
            sys.exit(f"mememo: {e}")
    print(f"saved {cid} -> {path}")
    for ref, date, claim, _ in auto:
        print(f"  supersedes {ref} {date or 'undated'} (same subject and attribute keys): {claim[:160]}")
    if auto:
        print(f"  not the same fact? undo with: supersede --undo {cid} {' '.join(x[0] for x in auto)}")
    try:
        con = index.connect()
        index.sweep(con)
        older = _older_versions(con, cid, a.claim) if a.type == "project" else []
    except sqlite3.Error as e:  # the card is on disk; the next sweep indexes it
        print(f"mememo: saved but not indexed yet ({e})", file=sys.stderr)
        return
    kept = [(x[0], {"card_id": x[0], "date": x[1], "claim": x[2]}) for x in same if x not in auto]
    older = kept + [o for o in older if o[0] not in {k for k, _ in kept}]
    if older:
        print(f"possible older versions, still live. If this replaces one: supersede {cid} <id or path>")
        for ref, h in older:
            scope = "" if h["card_id"] else " (replaces all prose in this file)"
            print(f"  {ref}{scope} {h['date'] or 'undated'} {h['claim'][:160]}")
    if kept:
        print(
            "  same subject and attribute keys, but more than its claim: if yours replaces it, add yours again with"
            f" its still-true facts in the body and --supersedes {cid}, <its id>"
        )


def _replaces(con, start, target):
    """Does any card in start replace target, directly or through other cards? That link back would hide both."""
    todo, seen = list(start), set()
    while todo:
        ref = todo.pop()
        if ref in seen:
            continue
        seen.add(ref)
        for (linked,) in con.execute(
            "select distinct supersedes from chunks where card_id=? and current=1 and supersedes is not null", (ref,)
        ):
            if target in store.refs(linked):
                return True
            todo += store.refs(linked)
    return False


def cmd_supersede(a):
    con = index.connect()
    index.sweep(con)
    row = con.execute("select path from chunks where card_id=? and current=1", (a.new,)).fetchone()
    if not row:
        sys.exit(f"mememo: no card {a.new}")
    old = store.refs(",".join(a.old))
    if not a.undo:
        _check_refs(con, old)
        if a.new in old:
            sys.exit("mememo: a card cannot supersede itself")
        if _replaces(con, old, a.new):
            sys.exit(
                f"mememo: {a.new} is already replaced by one of those; undo that first: supersede --undo <new> <old>"
            )
    try:
        store.link_supersedes(os.path.join(store.mem_root(), *row[0].split("/")), a.new, old, a.undo)
    except (ValueError, OSError) as e:
        sys.exit(f"mememo: {e}")
    index.sweep(con)
    print(f"{a.new} {'no longer' if a.undo else 'now'} supersedes {', '.join(old)}")
    for ref in [r for r in old if not a.undo and not r.startswith("m-")]:
        hidden, live = con.execute(
            "select coalesce(sum(superseded), 0), coalesce(sum(1 - superseded), 0) from chunks"
            " where current=1 and card_id is null and path=?",
            (ref,),
        ).fetchone()
        print(f"  {ref}: {hidden} prose note(s) hidden, {live} dated later and still live; its cards are untouched")


def cmd_search(a):
    con = index.connect()
    index.sweep(con)
    hits = search.search(con, a.query, store.lane_for(os.getcwd()), k=a.k, include_old=a.all)
    if not hits:
        print("no matching memory")
    for h in hits:
        print(f"{search._label(h)} {h['claim']}")
        if h["keys"]:  # for a card that restates it: same keys replace it
            print(f"    keys: {h['keys'][: store.KEYS_MAX]}")
        if a.full and h["body"]:
            print("    " + h["body"].replace("\n", "\n    "))


def cmd_live(a):
    live.remember(os.getcwd())
    known = live.repos()
    here = store.lane_for(os.getcwd())
    pick = [k for k in known if a.repo.lower() in (k, k[6:], k.rsplit("/", 1)[1])] if a.repo else [here]
    if len(pick) != 1 or pick[0] not in known:
        names = ", ".join(sorted(k[6:] for k in pick if k in known) or sorted(k[6:] for k in known)) or "none yet"
        sys.exit(f"mememo: which repo is {a.repo or 'this folder'!r}? Known: {names}")
    print(live.block(pick[0], max_age=0))


def cmd_notes(a):
    con = index.connect()
    index.sweep(con)
    found = notes.collect(con, a.repo, a.mentions)
    if a.json:
        print(json.dumps(found, ensure_ascii=False, indent=2))
        return
    if not found:
        print(f"no live notes about {a.repo}")
    for n in found:
        print(f"[{n['ref']} {n['type']} {n['date'] or 'undated'} | {n['path']}] {n['claim']}")


def cmd_show(a):
    con = index.connect()
    index.sweep(con)
    if a.ref.startswith("m-"):
        rows = con.execute(
            "select path, claim, body, date, current, superseded from chunks where card_id=?"
            " order by current desc, last_seen desc, id",
            (a.ref,),
        ).fetchall()
        if not rows:
            sys.exit(f"mememo: no card {a.ref}")
        rows = [r for r in rows if r[4]] or rows[:1]
        path, claim, _, date, cur, sup = rows[0]
        state = "SUPERSEDED" if sup else "" if cur else "DELETED"
        print(f"{a.ref} {date} {path} {state}\n## {claim}\n" + "\n\n".join(r[2] for r in rows if r[2]))
        return
    full = os.path.join(store.mem_root(), *a.ref.split("/"))
    if not os.path.exists(full):
        sys.exit(f"mememo: no file {a.ref}")
    with open(full, encoding="utf-8") as f:
        sys.stdout.write(f.read())


def cmd_sweep(a):
    print(f"{index.reindex() if a.rebuild else index.sweep()} file(s) changed")


def cmd_status(a):
    con = index.connect()
    index.sweep(con)
    q = lambda s: con.execute(s).fetchone()[0]  # noqa: E731
    print(f"mememo {__version__}  home {store.home()} ({binding.why})")
    print(
        f"files {q('select count(*) from files')}  chunks live {q('select count(*) from chunks where current=1 and superseded=0')}"
        f"  superseded {q('select count(*) from chunks where superseded=1')}  old {q('select count(*) from chunks where current=0')}"
    )
    print(f"lane here: {store.lane_for(os.getcwd())}  sqlite {sqlite3.sqlite_version}")
    log = os.path.join(store.home(), "hook.log")
    if os.path.exists(log):
        with open(log, encoding="utf-8") as f:
            tail = f.readlines()[-200:]
        ms = sorted(int(line.rsplit("ms=", 1)[1]) for line in tail if "UserPromptSubmit" in line and "ms=" in line)
        errs = [line for line in tail if " ERROR " in line]
        if ms:
            print(
                f"prompt hook: n={len(ms)} p50 {ms[len(ms) // 2]}ms p95 {ms[int(len(ms) * .95) - 1 if len(ms) > 1 else 0]}ms"
            )
        for e in errs[-3:]:
            print("hook error:", e.strip())


def _copy_md(src, dest, claude=False):
    """Copy src's .md files into dest, without Claude's MEMORY.md index; never overwrites. Returns (copied, skipped).
    mememo's own topic 'memory' is memory.md, so only a Claude folder (claude=True) skips it in any case."""
    os.makedirs(dest, exist_ok=True)
    n = skipped = 0
    for name in sorted(os.listdir(src)):
        full = os.path.join(src, name)
        index_md = name.lower() == "memory.md" if claude else name == "MEMORY.md"
        if not name.endswith(".md") or index_md or os.path.islink(full) or not os.path.isfile(full):
            continue  # a link could pull any file on the machine into memory
        target = os.path.join(dest, name)
        try:
            with open(full, "rb") as fin, open(target, "xb") as fout:
                try:
                    shutil.copyfileobj(fin, fout)
                except OSError:
                    fout.close()
                    os.remove(target)  # a half-written copy would read as "differs" forever
                    raise
        except FileExistsError:
            skipped += 1
            if os.path.islink(target) or not filecmp.cmp(full, target, shallow=False):
                print(f"kept {target}: differs from {full}; merge it by hand")
            continue
        shutil.copystat(full, target)
        n += 1
    return n, skipped


def _md_dirs(root):
    """(relative folder, folder) for each folder with memory files; links and junctions are not followed."""
    for dirpath, dirs, names in os.walk(root):
        real = os.path.realpath(dirpath)
        rel = os.path.relpath(dirpath, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        linked = [
            d for d in dirs if not binding._same(os.path.realpath(os.path.join(dirpath, d)), os.path.join(real, d))
        ]
        for d in linked:
            print(f"skipped linked folder {os.path.join(dirpath, d)}")
        if depth >= 3:  # lanes are at most 3 deep
            for d in dirs:
                with contextlib.suppress(OSError):
                    if any(n.endswith(".md") for n in os.listdir(os.path.join(dirpath, d))):
                        print(f"skipped {os.path.join(dirpath, d)}: deeper than a lane")
        dirs[:] = [d for d in dirs if d not in linked and depth < 3]
        if any(n.endswith(".md") and n != "MEMORY.md" for n in names):
            yield os.path.relpath(dirpath, root).replace(os.sep, "/"), dirpath


def _lanes_in(root):
    lanes, other = [], []
    for rel, d in _md_dirs(root):
        (lanes if store.valid_lane(rel) else other).append((rel, d))
    for rel, _ in other:
        print(f"skipped {rel}/: not a lane (global, repos/<owner>/<repo>, dirs/<slug>)")
    return lanes


def _lane_dir(lane):
    target = os.path.join(store.mem_root(), *lane.split("/"))
    if not _inside(target, store.mem_root()):  # realpath resolves a linked parent even before the folder exists
        sys.exit(f"mememo: {target} leads outside {store.mem_root()}")
    return target


def cmd_import(a):
    src = os.path.expanduser(a.src)
    if not os.path.isdir(src):
        sys.exit(f"mememo: no folder {src}")
    if a.tree:
        if a.lane:
            sys.exit("mememo: --tree keeps the export's own lanes; drop --lane")
        lanes = _lanes_in(src)
        if not lanes:
            sys.exit(f"mememo: no lane folders (global, repos/<owner>/<repo>, dirs/<slug>) in {src}")
        targets = [(_lane_dir(lane), d) for lane, d in lanes]  # refuse before copying anything
        n = skipped = 0
        for target, d in targets:
            c, s = _copy_md(d, target)
            n, skipped = n + c, skipped + s
        dest = store.mem_root()
    else:
        if not store.valid_lane(_lane(a.lane)):
            sys.exit(f"mememo: invalid lane {_lane(a.lane)!r}: use global, repos/<owner>/<repo> or dirs/<slug>")
        dest = _lane_dir(_lane(a.lane))
        n, skipped = _copy_md(src, dest, claude=True)
    index.sweep()
    print(f"imported {n} file(s) into {dest}" + (f", kept {skipped} existing" if skipped else ""))


def _inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    try:
        return binding._same(os.path.commonpath([path, root]), root)
    except ValueError:  # another drive
        return False


def cmd_export(a):
    dest = os.path.abspath(os.path.expanduser(a.dest))
    if _inside(dest, store.home()):
        sys.exit(f"mememo: {dest} is inside the memory home {store.home()}; export somewhere else")
    if a.lane:
        lane = _lane(a.lane)
        src = os.path.join(store.mem_root(), *lane.split("/"))
        if not store.valid_lane(lane) or not os.path.isdir(src):
            sys.exit(
                f"mememo: no lane {lane!r}; 'mememo notes <lane>' or the folders under {store.mem_root()} list them"
            )
        index_md = os.path.join(dest, "MEMORY.md")  # Claude's auto memory finds topic files through this index
        if os.path.exists(dest) and not os.path.isdir(dest):
            sys.exit(f"mememo: {dest} is a file")
        if os.path.islink(index_md):
            sys.exit(f"mememo: {index_md} is a link; add the files to it by hand")
        listed = ""
        if os.path.exists(index_md):
            try:
                with open(index_md, encoding="utf-8") as f:
                    listed = f.read()
            except UnicodeDecodeError:
                sys.exit(f"mememo: {index_md} is not UTF-8; nothing exported")
        had = set(os.listdir(dest)) if os.path.isdir(dest) else set()
        n, skipped = _copy_md(src, dest, claude=True)
        if os.path.exists(os.path.join(src, "memory.md")):
            print(
                f"skipped {lane}/memory.md: a Claude folder's MEMORY.md has that name; save its notes under another topic"
            )
        missing = [
            n
            for n in sorted(set(os.listdir(dest)) - had)
            if n.endswith(".md") and n != "MEMORY.md" and f"({n})" not in listed
        ]
        if missing:
            with open(index_md, "a", encoding="utf-8") as f:
                f.write("" if not listed or listed.endswith("\n") else "\n")
                f.writelines(f"- [{n[:-3]}]({n})\n" for n in missing)
    else:
        n = skipped = 0
        for rel, d in _md_dirs(store.mem_root()):  # every memory file up to lane depth, lane or not
            c, s = _copy_md(d, os.path.join(dest, *rel.split("/")) if rel != "." else dest)
            n, skipped = n + c, skipped + s
    print(f"exported {n} file(s) to {dest}" + (f", kept {skipped} existing there" if skipped else ""))


def cmd_restore(a):
    print(f"restored {a.path} from {index.restore_snapshot(a.path, a.n)}")
    index.sweep()


def hook_command(home=None, project=False):
    cmd = search.cli_command(home) + (" --project" if project else "")
    return cmd.replace(search.base_python(), search.base_python(windowed=True), 1)


def hooks_config(home=None, project=False):
    cmd = hook_command(home, project)
    h = lambda **kw: [{**kw, "hooks": [{"type": "command", "command": cmd, "timeout": 10}]}]  # noqa: E731
    stop = [{"hooks": [{"type": "command", "command": cmd, "timeout": 60, "async": True}]}]
    return {"SessionStart": h(matcher="startup|clear|compact"), "UserPromptSubmit": h(), "Stop": stop}


def _write_settings(path, cfg):
    real = os.path.realpath(path)  # a dotfiles link keeps pointing at the file it links
    folder = os.path.dirname(real) or "."
    os.makedirs(folder, exist_ok=True)
    if os.path.exists(real):
        while True:  # the clock can tick coarser than two quick writes
            backup = f"{path}.mememo-backup-{time.strftime('%Y%m%d%H%M%S')}-{time.time_ns() % 10**9:09d}"
            try:
                with open(real, "rb") as fin, open(backup, "xb") as fout:
                    shutil.copyfileobj(fin, fout)
                shutil.copymode(real, backup)  # a 600 settings file holds secrets: so does its backup
                break
            except FileExistsError:
                time.sleep(0.001)
        old = sorted(
            n
            for n in os.listdir(os.path.dirname(path) or ".")
            if re.fullmatch(re.escape(os.path.basename(path)) + r"\.mememo-backup-\d{14}-\d{9}", n)
        )
        for n in old[:-5]:  # backups can hold secrets: keep our newest five; older-style ones stay
            os.remove(os.path.join(os.path.dirname(path) or ".", n))
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".mememo-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
            f.write("\n")
        if os.path.exists(real):
            shutil.copymode(real, tmp)
        os.replace(tmp, real)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def _read_settings(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            cfg = json.load(f)
    except ValueError:  # empty, broken or UTF-16
        cfg = None
    hooks = cfg.get("hooks", {}) if isinstance(cfg, dict) else None
    if not isinstance(hooks, dict) or not all(
        isinstance(v, list) and all(isinstance(e, dict) and isinstance(e.get("hooks", []), list) for e in v)
        for v in hooks.values()
    ):
        sys.exit(f"mememo: {path} is not a settings file with a hooks object; left unchanged")
    return cfg


SLASH = """---
description: Turn mememo on (its own memory) or off (Claude's native memory)
argument-hint: on | off | status
allowed-tools: Bash({cmd} slash:*)
---
<!-- written by mememo install -->
Run this with the Bash tool exactly as written and show its output.

{cmd} slash $ARGUMENTS

After on or off, tell the user it takes effect in sessions started from now on.
"""


def _write_slash(home=None):
    path = os.path.join(os.path.dirname(binding.user_settings()), "commands", "mememo.md")
    if os.path.exists(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            if "written by mememo install" not in f.read():
                return  # the user's own /mememo
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        cmd = search.cli_command(home)
        text = SLASH.format(cmd=cmd)
        if ")" in cmd:  # would end the permission rule early; Claude asks instead
            text = text.replace(f"allowed-tools: Bash({cmd} slash:*)\n", "")
        f.write(text)


def _sidecar(path):
    """What uninstall needs to put back, and what 'on' needs to restore."""
    try:
        with open(f"{path}.mememo-state", encoding="utf-8") as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_sidecar(path, state):
    if state:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(f"{path}.mememo-state", "w", encoding="utf-8") as f:
            json.dump(state, f)
    else:
        with contextlib.suppress(FileNotFoundError):
            os.remove(f"{path}.mememo-state")


def _legacy_auto_off(path, state, cfg):
    """2.4.0 and older set autoMemoryEnabled=false on install and kept no record: treat that false as theirs."""
    if "installed" in state or cfg.get("autoMemoryEnabled") is not False:
        return False
    try:
        return bool(binding._installed(path, None))
    except (OSError, ValueError):
        return False


def cmd_install(a):
    path = os.path.expanduser(a.settings or binding.user_settings())
    state = _sidecar(path)
    found = None
    if a.cmd == "on":  # off then on changes nothing: same home, same auto memory choice
        try:
            found = binding._installed(path, None) if os.path.exists(path) else None
        except ValueError as e:
            sys.exit(f"mememo: {e}")
        a.home = found[0] if found else state.get("home")
        a.keep_auto_memory = bool(found) or bool(state.get("kept_auto_memory"))
    try:
        home = binding.check(binding.clean(a.home)) if a.home else None
    except ValueError as e:
        sys.exit(f"mememo: {e}")
    cfg = _read_settings(path) if os.path.exists(path) else {}
    hooks = cfg.setdefault("hooks", {})
    project = not binding._same(path, binding.user_settings())
    for event, entries in hooks_config(home, project).items():
        hooks[event] = _without_ours(hooks.get(event, [])) + entries
    before = cfg.get("autoMemoryEnabled")
    kept = {"installed": True}
    if "auto_memory_before" in state:
        kept["auto_memory_before"] = state["auto_memory_before"]
    elif _legacy_auto_off(path, state, cfg):
        kept["auto_memory_before"] = None
    if not a.keep_auto_memory and before is not False:
        cfg["autoMemoryEnabled"] = False
        kept["auto_memory_before"] = before  # uninstall puts back only what install changed
    _save_sidecar(path, {**state, **kept})  # before the settings: a failed write loses nothing
    _write_settings(path, cfg)
    _save_sidecar(path, kept)
    if home:
        binding.remember_home(home)
    if not project:
        _write_slash(home)
    print(
        f"installed mememo hooks into {path}"
        + (f" bound to {home}" if home else "")
        + ("" if a.keep_auto_memory else " (autoMemoryEnabled=false)")
    )


def _ours(hook):
    cmd = hook.get("command")
    return isinstance(cmd, str) and re.search(r"mememo[\\/]hook\.py", cmd) is not None


def _without_ours(entries):
    """Entries with mememo's hooks taken out; an entry left with no hooks goes too."""
    out = []
    for e in entries:
        hs = [h for h in e.get("hooks", []) if not (isinstance(h, dict) and _ours(h))]
        if hs or not e.get("hooks"):
            out.append({**e, "hooks": hs} if "hooks" in e else e)
    return out


def cmd_uninstall(a):
    path = os.path.expanduser(a.settings or binding.user_settings())
    if not os.path.exists(path):
        sys.exit(f"mememo: no settings file {path}")
    cfg = _read_settings(path)
    found = binding._installed(path, None)
    hooks = cfg.get("hooks", {})
    removed = 0
    for event in list(hooks):
        kept = _without_ours(hooks[event])
        removed += sum(len(e.get("hooks", [])) for e in hooks[event]) - sum(len(e.get("hooks", [])) for e in kept)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if "hooks" in cfg and not hooks:
        del cfg["hooks"]
    state = _sidecar(path)
    if removed and "auto_memory_before" not in state and _legacy_auto_off(path, state, cfg):
        state["auto_memory_before"] = None
    native = "auto_memory_before" in state and cfg.get("autoMemoryEnabled") is False
    if native:
        before = state["auto_memory_before"]
        if before is None:
            del cfg["autoMemoryEnabled"]
        else:
            cfg["autoMemoryEnabled"] = before
    if not removed and not native:
        sys.exit(f"mememo: no mememo hooks in {path}; nothing changed")
    _write_settings(path, cfg)
    back = {"home": found[0]} if found and found[0] else {}  # what 'on' restores
    if not native:
        back["kept_auto_memory"] = True
    _save_sidecar(path, back if binding._same(path, binding.user_settings()) else {})  # only 'on' reads it
    print(
        f"removed {removed} mememo hook(s) from {path}"
        + (" and turned Claude's auto memory back on" if native else "")
        + ". Memory files are kept; restart sessions."
    )


def cmd_slash(a):
    if a.action == "status":
        try:
            found = binding._installed(binding.user_settings(), None)
        except (OSError, ValueError):
            found = None
        print(f"mememo is {'on' if found else 'off'} for new sessions ({binding.user_settings()})")
        _pick_home(found[0] if found and found[0] else None)
        return cmd_status(a)
    a.cmd, a.settings, a.home, a.keep_auto_memory = a.action, None, None, False
    (cmd_install if a.action == "on" else cmd_uninstall)(a)


def _pick_home(explicit):
    """--home, else MEMEMO_HOME, else the home the project's settings name for this folder, else ~/.mememo."""
    if explicit:
        binding.bind(explicit)
    elif binding.bound:  # the hook entry already bound it
        return
    elif os.environ.get("MEMEMO_HOME"):
        binding.why = "MEMEMO_HOME"
    else:
        try:
            found = binding.project_home(os.getcwd())
        except (OSError, ValueError) as e:
            sys.exit(f"mememo: cannot tell whose memory this folder uses: {e}. Name it with --home <folder>.")
        if found:
            binding.bind(found[0], f"bound by {found[1]}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="mememo", description="Unlimited local memory for coding agents.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--home", dest="use_home", help="memory folder to use; see 'status' for which one is in effect")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("add", help="save a memory card")
    s.add_argument("--claim", required=True)
    s.add_argument("--body", help='card body; "-" reads stdin')
    s.add_argument("--type", default="project", choices=store.TYPES)
    s.add_argument("--topic", default="notes")
    s.add_argument("--lane", help="global (default), here, or an explicit lane path")
    s.add_argument("--supersedes", help="card ids or memory file paths this replaces, comma-separated")
    s.add_argument("--src")
    s.add_argument("--keys", help="search words beside the claim, comma-separated: subject, attribute, other words")
    s.add_argument(
        "--no-supersede", action="store_true", help="keep live cards with the same subject and attribute keys live"
    )
    s.set_defaults(fn=cmd_add)
    s = sub.add_parser("supersede", help="mark older notes as replaced by an existing card")
    s.add_argument("new", help="card id (m-...)")
    s.add_argument("old", nargs="+", help="card ids or memory file paths")
    s.add_argument("--undo", action="store_true", help="remove the link instead")
    s.set_defaults(fn=cmd_supersede)
    s = sub.add_parser("search", help="search memory")
    s.add_argument("query")
    s.add_argument("-k", type=int, default=8)
    s.add_argument("--full", action="store_true", help="print bodies")
    s.add_argument("--all", action="store_true", help="include superseded and deleted")
    s.set_defaults(fn=cmd_search)
    s = sub.add_parser("live", help="ask a repo's remote for its branches and tags now")
    s.add_argument("repo", nargs="?", help="name or owner/name of a checkout mememo has seen; default: this folder")
    s.set_defaults(fn=cmd_live)
    s = sub.add_parser("notes", help="list every live note about a repo or lane")
    s.add_argument("repo", help="repo name, owner/name or lane")
    s.add_argument("--json", action="store_true")
    s.add_argument("--mentions", action="store_true", help="also notes that name the repo only in their body")
    s.set_defaults(fn=cmd_notes)
    s = sub.add_parser("show", help="print a card (m-...) or memory file path")
    s.add_argument("ref")
    s.set_defaults(fn=cmd_show)
    s = sub.add_parser("sweep", help="sync index with files")
    s.add_argument("--rebuild", action="store_true")
    s.set_defaults(fn=cmd_sweep)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    s = sub.add_parser("vectors", help="optional meaning-based search (needs the mememo[vectors] extra)")
    s.add_argument("action", choices=("on", "off", "status"))
    s.add_argument("--from", dest="source", help="folder with the model files, for machines without internet")
    s.add_argument("--models", help="where to keep the model (shared between homes); default ~/.cache/mememo/models")
    s.add_argument("--python", help="interpreter that has the extra installed; default: found automatically")
    s.set_defaults(fn=vectors.cmd)
    s = sub.add_parser("import", help="copy markdown memory files (e.g. a Claude memory dir)")
    s.add_argument("src")
    s.add_argument("--lane")
    s.add_argument("--tree", action="store_true", help="src is a whole 'mememo export': keep its lane folders")
    s.set_defaults(fn=cmd_import)
    s = sub.add_parser("export", help="copy memory files out as plain markdown")
    s.add_argument("dest")
    s.add_argument("--lane", help="only this lane, flat (e.g. into a Claude memory dir); default: every lane")
    s.set_defaults(fn=cmd_export)
    s = sub.add_parser("restore", help="restore a file from history")
    s.add_argument("path")
    s.add_argument("-n", type=int, default=-1, help="snapshot index, default latest")
    s.set_defaults(fn=cmd_restore)
    s = sub.add_parser("install", help="add hooks to a Claude Code settings file")
    s.add_argument("--settings", help="default: the user settings ($CLAUDE_CONFIG_DIR or ~/.claude)")
    s.add_argument(
        "--home", help="memory folder these hooks use, e.g. for one project; default: MEMEMO_HOME or ~/.mememo"
    )
    s.add_argument("--keep-auto-memory", action="store_true")
    s.set_defaults(fn=cmd_install)
    s = sub.add_parser("slash", help="what the /mememo command runs")
    s.add_argument("action", nargs="?", default="status", choices=("on", "off", "status"))
    s.set_defaults(fn=cmd_slash)
    s = sub.add_parser("on", help="mememo memory on: install into the user's Claude settings")
    s.set_defaults(fn=cmd_install, settings=None, home=None, keep_auto_memory=False)
    s = sub.add_parser("off", help="mememo off, Claude's native memory back on (uninstall from the user's settings)")
    s.set_defaults(fn=cmd_uninstall, settings=None)
    s = sub.add_parser("uninstall", help="remove mememo hooks and turn Claude's auto memory back on")
    s.add_argument("--settings", help="default: the user settings ($CLAUDE_CONFIG_DIR or ~/.claude)")
    s.set_defaults(fn=cmd_uninstall)
    s = sub.add_parser("capture", help="automatic capture of notes from finished turns (default off)")
    s.add_argument("action", choices=["on", "auto", "off", "status", "run"])
    s.set_defaults(fn=capture.cmd_capture)
    s = sub.add_parser("review", help="list, accept, reject or undo captured notes")
    s.add_argument("action", nargs="?", choices=["accept", "reject", "undo"])
    s.add_argument("ids", nargs="*", help="item numbers, or all")
    s.add_argument("--replaces", action="append", help="with accept: a closest old card id shown by review")
    s.set_defaults(fn=capture.cmd_review)
    for stream in (sys.stdin, sys.stdout, sys.stderr):  # Windows pipes default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    a = p.parse_args(argv)
    if a.fn not in (cmd_install, cmd_uninstall, cmd_slash):
        _pick_home(a.use_home)
    a.fn(a)


if __name__ == "__main__":
    main()
