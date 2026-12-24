"""SQLite FTS5 index over memory files. Derived and rebuildable; chunks are only marked old, and deleted only for a secret."""

import hashlib
import os
import re
import shutil
import sqlite3
import time

from . import store

VERSION = 5  # bump when chunk dates, supersede rules or secret patterns change: the next sweep rereads every file
_DAY = re.compile(r"\b20\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b")
_LOG_DAY = re.compile(rf"^[\s>*#\[(-]*({_DAY.pattern})", re.M)
SCHEMA = """
create table if not exists files(path text primary key, lane text, type text, description text,
  mtime real, size int, sha text);
create table if not exists chunks(id integer primary key, sha text unique, path text, lane text, type text,
  card_id text, supersedes text, date text, src text, claim text, body text,
  current int default 1, superseded int default 0, first_seen real, last_seen real, keys text);
create index if not exists chunks_path on chunks(path);
create index if not exists chunks_card on chunks(card_id);
"""
# fts is origin/main's index, so search can return what main returns; fts_k also has the keys. Triggers keep fts_k in
# step with chunks, whichever build writes them (main writes fts by hand and knows nothing of fts_k).
FTS = """create virtual table if not exists fts using fts5(claim, body, content='chunks', content_rowid='id',
  tokenize='porter unicode61')"""
_ADD = "insert into fts_k(rowid, claim, body, keys) values(new.id, new.claim, new.body, new.keys);"
_DROP = "insert into fts_k(fts_k, rowid, claim, body, keys) values('delete', old.id, old.claim, old.body, old.keys);"
FTS_K = (
    "create virtual table fts_k using fts5(claim, body, keys, content='chunks', content_rowid='id',"
    " tokenize='porter unicode61')",
    f"create trigger fts_k_add after insert on chunks begin {_ADD} end",
    f"create trigger fts_k_drop after delete on chunks begin {_DROP} end",
    f"create trigger fts_k_edit after update of claim, body, keys on chunks begin {_DROP} {_ADD} end",
)


def db_path():
    return os.path.join(store.home(), "index.db")


def connect(readonly=False):
    if readonly:
        uri = db_path().replace("%", "%25").replace("?", "%3F").replace("#", "%23")
        con = sqlite3.connect(f"file:{uri}?mode=ro", uri=True, timeout=0.2)
        try:
            if "keys" not in _columns(con, "chunks") or not _columns(con, "fts_k"):
                try:
                    connect().close()  # an index from before search keys: upgraded once, so search reads keys
                except sqlite3.Error:  # a read-only volume: read it as it is, without keys
                    if "keys" not in _columns(con, "chunks"):
                        con.execute("create temp view chunks as select *, null as keys from main.chunks")
            con.execute("pragma query_only=1")
        except sqlite3.Error:
            con.close()  # Windows cannot delete a damaged file that is still open
            raise
        return con
    os.makedirs(store.home(), exist_ok=True)
    con = sqlite3.connect(db_path(), timeout=5, isolation_level=None)
    try:
        con.execute("pragma journal_mode=wal")
        con.executescript(SCHEMA)
        if "keys" not in _columns(con, "chunks") or "keys" in _columns(con, "fts") or not _triggered(con):
            _add_keys(con)
        if "pinned" not in _columns(con, "chunks"):
            _add_pinned(con)
        con.execute(FTS)
    except sqlite3.Error:
        con.close()  # Windows cannot delete a damaged file that is still open
        raise
    return con


def _columns(con, table):
    return {r[1] for r in con.execute(f"pragma table_info({table})")}


def _triggered(con):
    return con.execute("select 1 from sqlite_master where name='fts_k_edit'").fetchone() is not None


def fts(con):
    """The full-text table that also has the keys: fts_k, or fts in a read-only index from before keys."""
    return "fts_k" if _columns(con, "fts_k") else "fts"


def _add_keys(con):
    """An index from before search keys: the next sweep rereads every file and fills them in."""
    con.execute("begin immediate")
    try:
        if "keys" not in _columns(con, "chunks"):  # another process may have done it while this one waited
            con.execute("alter table chunks add column keys text")
            con.execute("pragma user_version=0")
        if "keys" in _columns(con, "fts") or not _triggered(con):  # or an fts with keys from a dev build
            for trigger in ("fts_k_add", "fts_k_drop", "fts_k_edit"):
                con.execute(f"drop trigger if exists {trigger}")
            con.execute("drop table if exists fts")
            con.execute("drop table if exists fts_k")
            con.execute(FTS)
            for statement in FTS_K:
                con.execute(statement)
            con.execute("insert into fts(fts) values('rebuild')")
            con.execute("insert into fts_k(fts_k) values('rebuild')")
        con.execute("commit")
    except BaseException:
        con.execute("rollback")
        raise


def _add_pinned(con):
    """An index from before pins: files written since get their pins on the next sweep that reads them."""
    con.execute("begin immediate")
    try:
        if "pinned" not in _columns(con, "chunks"):  # another process may have done it while this one waited
            con.execute("alter table chunks add column pinned int default 0")
            con.execute("pragma user_version=0")  # pins already in files are read again
        con.execute("commit")
    except BaseException:
        con.execute("rollback")
        raise


def pins(con, lane):
    """[(card id, type, date, claim)] of live pinned cards in lane and global: rules first, then newest first."""
    if "pinned" not in _columns(con, "chunks"):  # a read-only index from before pins
        return []
    return con.execute(
        "select card_id, type, max(date), claim from chunks where pinned=1 and current=1 and superseded=0"
        " and card_id is not null and lane in (?, 'global') group by card_id"
        " order by type in ('feedback', 'user') desc, max(date) desc, card_id desc",
        (lane,),
    ).fetchall()


def pinned_among(con, refs):
    """Is any of these card ids pinned? A note that replaces a pinned one takes its pin."""
    ids = [r for r in refs if r.startswith("m-")]
    if not ids or "pinned" not in _columns(con, "chunks"):
        return False
    q = f"select 1 from chunks where pinned=1 and current=1 and card_id in ({','.join('?' * len(ids))})"
    return con.execute(q, ids).fetchone() is not None


def same_slot(con, lane, type_, keys):
    """[(card id, date, claim, bare)] of live cards of this lane and type whose keys start with the same subject and
    attribute: the fact a new card with these keys restates. Never across lanes, never on a guess from the wording.
    bare: the card holds nothing beyond its claim, so hiding it loses nothing (see _bare)."""
    want = store.slot(keys)
    if not want:
        return []
    rows = con.execute(
        "select card_id, date, claim, keys, body from chunks where current=1 and superseded=0 and card_id is not null"
        " and keys is not null and lane=? and type=? order by date, card_id",
        (lane, type_),
    )
    out, bare = {}, {}
    for cid, date, claim, k, body in rows:
        if store.slot(k) == want:
            out[cid] = (cid, date, claim)
            bare[cid] = bare.get(cid, True) and _bare(claim, body)
    return [(*v, bare[cid]) for cid, v in out.items()]


_SAID = re.compile(r'^(?:The user said|The agent reported) on [\d-]+: "(.*?)"$', re.M)


def _bare(claim, body):
    """No word in the body that the claim lacks, once capture's "The user said on <date>:" around a quote is set
    aside: an empty body, a quote of the claim, or the claim again. Words are split on whitespace and lose only the
    punctuation around them, so "/srv/zebra/data" is not "/srv/zebra-data". "The admin port is 9000" under "Zebra
    listens on port 5433" is not bare, in a quote or not, and neither is a body that drops the claim's "not". Each
    sentence of the body is the claim or its start (_runs): "Heron Worker. Heron Worker calls Heron API." is bare under
    "Heron Worker calls Heron API", "Heron API calls Heron Worker" is not, and neither is "Zebra port is 5433" under
    "Zebra port is 9000 and Heron port is 5433"."""
    words, text = _tokens(claim), _SAID.sub(r"\1", body.replace("\r\n", "\n"), count=1)
    said = _tokens(text)
    return _runs(text, claim) and (not said or _negated(said) == _negated(words))


_SENTENCE = re.compile(r"([.;!?]+[\"')\]]*(?:\s+|$)|\n)")


def _runs(text, claim):
    """Each sentence of text starts where a sentence of the claim starts and follows the claim from there; a line after
    a line break goes on with the run before it or starts over. So "Zebra port is\n5433" and "Zebra port? 5433." join
    no two runs, and "Owner is Lee" is no restatement of "Owner is Dana. Backup owner is Lee"."""
    words, heads = _tokens(claim), {0}
    for piece in _SENTENCE.split(claim)[::2]:
        heads.add(max(heads) + len(_tokens(piece)))
    pieces, ends, wrap = _SENTENCE.split(text), None, False
    for piece, sep in zip(pieces[::2], pieces[1::2] + [""]):
        part = _tokens(piece)
        if part:
            starts = heads | ends if wrap else heads
            ends = {i + len(part) for i in starts if words[i : i + len(part)] == part}
            if not ends:
                return False
        wrap = sep == "\n" and (bool(part) or wrap)
    return True


def _tokens(text):
    words = (w.strip(".,;:!?\"'()[]{}") for w in text.split())
    return [w for w in (w.lower() if w.replace("'", "").isalpha() else w for w in words) if w]


def _negated(words):
    return {"not" if w.endswith("n't") else w for w in words if w in ("not", "no", "never") or w.endswith("n't")}


def _snapshot(rel, text, sha, fold_appends=True):
    """Save a version. A pure append replaces the previous snapshot, which it fully contains."""
    d = os.path.join(store.home(), "history", *rel.split("/"))
    os.makedirs(d, exist_ok=True)
    snaps = sorted(os.listdir(d))
    if any(n.endswith(f"-{sha[:8]}.md") for n in snaps):
        return
    if fold_appends and snaps:
        with open(os.path.join(d, snaps[-1]), encoding="utf-8", errors="replace") as f:
            prev = f.read()
        if text.startswith(prev):
            os.remove(os.path.join(d, snaps[-1]))
    name = f"{time.strftime('%Y%m%dT%H%M%S')}{time.time_ns() // 1000 % 1000000:06d}-{sha[:8]}.md"
    with open(os.path.join(d, name), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _text_date(text, limit):
    """First ISO date in text, up to limit: notes lead with the day they were written, deadlines come later."""
    return next((d for d in _DAY.findall(text) if d <= limit), None)


def _note_date(heading, body, limit):
    """A running log (lines that start with a date) is as new as its newest entry."""
    head = _text_date(heading, limit)
    log = [d for d in _LOG_DAY.findall(body) if d <= limit]
    return max([*log, head or ""]) if log else head or _text_date(body, limit)


def _card_date(card, body, limit):
    """The card's own date if it has an ISO day, else one from its text, else the time inside a generated id."""
    own = _DAY.match((card["date"] or "").replace("T", " "))
    if own:
        return own[0]
    minted = re.fullmatch(r"m-([0-9a-f]{13})[0-9a-f]{8}", card["card_id"])
    return _note_date("", body, limit) or (
        time.strftime("%Y-%m-%d", time.localtime(int(minted[1], 16) / 1e6)) if minted else None
    )


def _index_file(con, rel, text, now, mtime, redate=False):
    meta, _ = store.parse_frontmatter(text)
    saved = time.strftime("%Y-%m-%d", time.localtime(mtime + 86400))  # a day of slack for dates written in UTC
    near = _text_date(meta.get("description", ""), saved)
    lane = rel.rsplit("/", 1)[0] if "/" in rel else store.GLOBAL
    type_ = meta.get("type") if meta.get("type") in store.TYPES else "project"
    live = set()
    for c in store.chunks(rel, text):
        claim, body, keys = store.redact(c["claim"]), store.redact(c["body"]), c["keys"] and store.redact(c["keys"])
        kind = c.get("type") or type_
        key = "\0".join(str(c[k]) for k in ("card_id", "supersedes", "date", "src"))
        key += f"\0{keys}" if keys else ""  # the hash of a card without keys stays what it was
        csha = hashlib.sha256(f"{rel}\0{key}\0{claim}\0{body}".encode()).hexdigest()
        live.add(csha)
        # Prose takes its own date, else the date of the prose above it, else none. Never the file time: a copy or
        # git clone resets that and would make old notes look new.
        if c["card_id"]:
            written = _card_date(c, body, saved)
        else:
            written = near = _note_date(c["heading"], body, saved) or near
        row = con.execute("select id, date from chunks where sha=?", (csha,)).fetchone()
        if row:
            if not redate:  # unchanged text cannot become newer
                written = min(written, row[1]) if written and row[1] else row[1]
            con.execute(
                "update chunks set current=1, last_seen=?, type=?, date=?, keys=?, pinned=? where id=?",
                (now, kind, written, keys or "", int(c["pin"]), row[0]),
            )
            continue
        cur = con.execute(
            "insert into chunks(sha,path,lane,type,card_id,supersedes,date,src,claim,body,first_seen,last_seen,keys,"
            "pinned) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                csha,
                rel,
                lane,
                kind,
                c["card_id"],
                c["supersedes"],
                written,
                c["src"],
                claim,
                body,
                now,
                now,
                keys or "",  # never null here: null is a row another build (origin/main) wrote without reading keys
                int(c["pin"]),
            ),
        )
        con.execute("insert into fts(rowid, claim, body) values(?,?,?)", (cur.lastrowid, claim, body))
    for cid, csha in con.execute("select id, sha from chunks where path=? and current=1", (rel,)).fetchall():
        if csha not in live:
            con.execute("update chunks set current=0, last_seen=? where id=?", (now, cid))
    return lane, type_, store.redact(meta.get("description", ""))


def sweep(con=None):
    """Sync the index with files on disk. Returns number of changed files."""
    own = con is None
    con = con or connect()
    con.execute("begin immediate")  # serializes concurrent sweeps from hooks and the CLI
    try:
        changed = _sweep(con, store.mem_root(), time.time())
        con.execute("commit")
    except BaseException:
        con.execute("rollback")
        raise
    finally:
        if own:
            con.close()
    return changed


def _mark_superseded(con):
    """A card replaces the card ids it names, and the prose in files it names unless that prose is dated later."""
    con.execute("update chunks set superseded=0 where superseded=1")
    links = con.execute(
        "select distinct date, supersedes from chunks where current=1 and supersedes is not null"
    ).fetchall()
    for date, linked in links:
        for ref in store.refs(linked):
            if ref.startswith("m-"):
                con.execute("update chunks set superseded=1 where card_id=?", (ref,))
            else:
                con.execute(
                    "update chunks set superseded=1 where path=? and card_id is null and current=1"
                    " and coalesce(date, '') <= ?",
                    (ref, date or ""),
                )


def _sweep(con, root, now):
    seen, changed = set(), 0
    stale = con.execute("pragma user_version").fetchone()[0] < VERSION
    known = {r[0]: r[1:] for r in con.execute("select path, mtime, size, sha from files")}
    # written by a build that does not read keys (origin/main): read again
    reread = {r[0] for r in con.execute("select distinct path from chunks where current=1 and keys is null")}
    for dirpath, _, names in os.walk(root):
        for n in names:
            if not n.endswith(".md"):
                continue
            full = os.path.join(dirpath, n)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            seen.add(rel)
            st = os.stat(full)
            old = None if rel in reread else known.get(rel)
            if not stale and old and old[0] == st.st_mtime and old[1] == st.st_size:
                continue
            with open(full, encoding="utf-8", errors="replace") as f:
                text = f.read()
            sha = hashlib.sha256(text.encode()).hexdigest()
            if not stale and old and old[2] == sha:
                con.execute("update files set mtime=?, size=? where path=?", (st.st_mtime, st.st_size, rel))
                continue
            _snapshot(rel, text, sha)
            lane, type_, desc = _index_file(con, rel, text, now, st.st_mtime, redate=stale)
            con.execute(
                "insert or replace into files values(?,?,?,?,?,?,?)",
                (rel, lane, type_, desc, st.st_mtime, st.st_size, sha),
            )
            changed += 1
    for rel in set(known) - seen:
        con.execute("update chunks set current=0, last_seen=? where path=?", (now, rel))
        con.execute("delete from files where path=?", (rel,))
        changed += 1
    if changed:
        _mark_superseded(con)
    if stale:
        for row in con.execute("select id, claim, body, keys from chunks where current=0").fetchall():
            if any(x and store.redact(x) != x for x in row[1:]):  # indexed before its secret was known; history/ has it
                con.execute("insert into fts(fts, rowid, claim, body) values('delete',?,?,?)", row[:3])
                con.execute("delete from chunks where id=?", row[:1])
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        gone = con.execute("select id, claim, body from chunks where current=0 and card_id is null").fetchall()
        con.executemany("update chunks set date=? where id=?", [(_note_date(c, b, today), i) for i, c, b in gone])
        con.execute(f"pragma user_version={VERSION}")
    return changed


def reindex():
    """Rebuild from files, in place: other tables (the vectors) and open connections survive. Old (deleted/edited-away)
    chunks survive only in history/ snapshots. A damaged database is replaced."""
    try:
        return _rebuild()
    except sqlite3.OperationalError:  # locked or busy, not damaged
        raise
    except sqlite3.DatabaseError:
        pass
    for suffix in ("", "-wal", "-shm"):
        for wait in range(50):  # the vectors server reads the -shm header for a moment every poll; Windows says busy
            try:
                os.remove(db_path() + suffix)
                break
            except FileNotFoundError:
                break
            except PermissionError:
                if wait == 49:
                    raise
                time.sleep(0.02)
    return sweep()


def _rebuild():
    con = connect()
    try:
        con.execute("begin immediate")
        con.execute("insert into fts(fts) values('delete-all')")
        con.execute("delete from chunks")
        con.execute("delete from files")
        con.execute("pragma user_version=0")
        from . import vectors  # a damaged vectors table alone is recreated, not a reason to lose the whole index

        vectors.repair(con)
        changed = _sweep(con, store.mem_root(), time.time())
        con.execute("commit")  # one transaction: a prompt meanwhile still reads the old index
        return changed
    finally:
        con.close()


def restore_snapshot(rel, which=-1):
    d = os.path.join(store.home(), "history", *rel.split("/"))
    pick = sorted(os.listdir(d))[which]
    dest = os.path.join(store.mem_root(), *rel.split("/"))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.exists(dest):  # keep the live version, including edits not yet swept
        with open(dest, encoding="utf-8", errors="replace") as f:
            live = f.read()
        _snapshot(rel, live, hashlib.sha256(live.encode()).hexdigest(), fold_appends=False)
    shutil.copyfile(os.path.join(d, pick), dest)
    return pick
