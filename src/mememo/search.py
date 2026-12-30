"""Query building, BM25 ranking, and the injected blocks. Stdlib only (hook path)."""

import datetime
import functools
import os
import re
import sqlite3
import sys

from . import binding, index, store, vectors

STOP = set("""
a about above after again all also am an and any are as at be because been before being below between both but by
can could did do does doing done down during each else even ever every few for from further get gets got had has
have having he her here hers him his how i if in into is it its itself just let like make me more most my no nor not
now of off on once only or other our out over own please same she should so some such than that the their them then
there these they this those through to too under until up us very via want was we were what when where which while
who whom why will with would you your yours yes ok okay thanks thank hi hey pls lets let's use using used need needs
new also again still really maybe sure right one two way thing things something anything someone help show tell give
look see try go going run check fix make add update change find work working works time now today yeah
""".split())

_NONWORD = re.compile(r"[^a-z0-9]+")
MAX_TERMS = 12
BUDGET_CHARS = 3200  # ~800 tokens
SESSION_CHARS = 9500  # Claude Code (2.1.358) replaces hook context over 10000 chars with a 2 KB preview: stay under
PIN_CHARS = 6500  # pinned notes at session start, ~1.6k tokens: about 50 one-line facts with dates; first in line
STALE_DAYS = 14  # a pinned fact this old is marked for checking; rules do not age
HEADER = (
    "Auto-recalled from mememo memory. Each note was true on its date, not necessarily today. If notes disagree, the "
    "newest date wins. Before stating a version, branch, PR or release as current, check the repo; if you cannot, "
    "give the note's date. If the answer is not in memory or the code, say you don't know instead of guessing."
)
NOTHING = (
    "<mememo-recall>\nMemory has nothing on this prompt. If it asks for a remembered fact, the answer is UNKNOWN unless"
    " the code or the user says otherwise.\n</mememo-recall>"
)
NOTHING_PINNED = (
    "<mememo-recall>\nNo other note matches this prompt. The pinned notes from session start still apply; beyond"
    " them, a remembered fact is UNKNOWN unless the code or the user says otherwise.\n</mememo-recall>"
)
# A question about where something stands now: the newest note is the answer, not the best-worded one.
_STATE = re.compile(
    r"\b(?:current|latest|newest|state|status|version|progress|resume|le(?:ft|ave) off|up to date"
    r"|where did we (?:stop|leave|end|finish|pause|get to)|where (?:are|were) we(?= (?:with|on|at|in|now)\b|\W*$)"
    r"|what(?:'?s| is) next)\b",
    re.I,
)
_STATE_WORDS = set(
    "current currently latest newest state status version progress resume continue left leave off date next release"
    " released stop stopped whats project repo repository codebase commit".split()
)


def is_state(prompt):
    # With many subject words it is a specific question, where wording beats recency.
    return bool(_STATE.search(prompt)) and len(terms(prompt, _STATE_WORDS)) <= 4


RARE_DOCS = 3  # a word at most this many notes have counts twice: it names the subject


def terms(prompt, skip=frozenset(), con=None, counts=None):
    """The prompt's words to search on. A long prompt keeps its MAX_TERMS rarest words that some note has (with con),
    so pasted text cannot push the one telling word out; without con, the longest."""
    words = re.findall(r"[a-z0-9]+", prompt.lower())
    out = list(dict.fromkeys(w for w in words if w not in STOP and w not in skip and len(w) > 1))
    if len(out) > 80:  # ponytail: a big paste is counted on its last 40 words (the question) and its 40 longest
        out = list(dict.fromkeys(out[-40:] + sorted(out, key=len, reverse=True)[:40]))
    df = {}
    if con is not None and len(out) > MAX_TERMS:  # short prompts: counting doubled false hits on bench/recall.py
        try:
            fts = index.fts(con)
            df = {
                t: con.execute(f"select count(*) from {fts} where {fts} match ?", (f'"{t}"',)).fetchone()[0]
                for t in out
            }
        except sqlite3.Error:
            df = {}
        if counts is not None:
            counts.update(df)
    if len(out) > MAX_TERMS:
        if df:  # a word no note has cannot find one, and would only lower every note's share of matched words
            out = sorted([t for t in out if df[t]] or out, key=lambda t: (df[t], -len(t)))[:MAX_TERMS]
        else:
            out = sorted(out, key=len, reverse=True)[:MAX_TERMS]
    return out


# Short forms people type and the words notes are written in: each matches the other.
_SHORT = {
    "prod": "production",
    "db": "database",
    "dbs": "databases",
    "env": "environment",
    "envs": "environments",
    "repo": "repository",
    "repos": "repositories",
    "config": "configuration",
    "msg": "message",
    "auth": "authentication",
    "dev": "development",
    "perf": "performance",
    "docs": "documentation",
    "info": "information",
    "admin": "administrator",
    "app": "application",
    "deps": "dependencies",
    "creds": "credentials",
    "pwd": "password",
    "k8s": "kubernetes",
}
_ALIAS = {**_SHORT, **{v: k for k, v in _SHORT.items()}}


def _forms(t):
    return (t, _ALIAS[t]) if t in _ALIAS else (t,)


def _stem(t):
    t = t[:-3] if len(t) > 6 and t.endswith("ing") else t  # the index matches "sampling" to "samples"
    return t[: max(4, len(t) - 2)]


def _matched(ts, text):
    """Number of query terms present in text, matching on a stem-like prefix, and with its alias; a short form only as
    a whole word, singular or plural, since its prefix is a common word ("app" in "apply", "prod" in "product")."""
    text = " " + _NONWORD.sub(" ", text.lower()) + " "
    return sum(1 for t in ts if _has(t, text))


def _has(t, text):
    return any(_whole_short(f).search(text) if f in _SHORT else " " + _stem(f) in text for f in _forms(t))


@functools.lru_cache(maxsize=64)
def _whole_short(a):
    a = a[:-1] if a.endswith("s") and a[:-1] in _SHORT else a
    return re.compile(rf" {re.escape(a)}(?:e?s)? ")


def _relevant(matched, total, score):
    # ponytail: gate tuned on the real corpus (negatives match <= 2 terms, <= 10.1 bm25); retune via eval if it drifts
    cov = matched / total
    return matched >= 3 or cov >= 0.6 or (cov >= 0.4 and score >= 12)


def _age(date):
    try:
        return max(0, (datetime.date.today() - datetime.date.fromisoformat(date)).days)
    except (TypeError, ValueError):
        return 0


_COLS = "c.sha, c.path, c.lane, c.type, c.card_id, c.date, c.claim, c.body, c.current, c.superseded, c.keys"
_RULES = ("feedback", "user")


def _newest_first(hits, ts):
    """By day, then creation time (card ids start with it); prose of the same day by file name, then wording."""
    return sorted(
        hits,
        key=lambda h: (h["date"] or "", h["card_id"] or "", bool(_matched(ts, h["path"])), h["score"]),
        reverse=True,
    )


def _subject(hits, ts):
    """Newest-first would put any note naming the project above the one about the subject ("What PostgreSQL version
    does Pelican use?"). Words found in fewer notes than the most common word name the subject: the notes with more of
    them go first, the rest keep their order behind them. A word no note has ("cities" against "city") decides
    nothing."""
    texts = [
        " " + _NONWORD.sub(" ", " ".join((h["path"], h["claim"], h["body"], h["keys"] or "")).lower()) for h in hits
    ]
    df = {t: sum(" " + _stem(t) in x for x in texts) for t in ts}
    top = max(df.values(), default=0)
    rare = [_stem(t) for t in ts if 0 < df[t] < top]
    has = [sum(" " + t in x for t in rare) for x in texts]
    return [h for _, _, h in sorted(zip((-n for n in has), range(len(hits)), hits))]


def _take(hits, k, floor=0.0):
    out, per_file = [], {}
    for h in hits:
        if len(out) >= k or (out and h["score"] < floor * out[0]["score"]):
            break
        if per_file.get(h["path"], 0) < 2:
            per_file[h["path"]] = per_file.get(h["path"], 0) + 1
            out.append(h)
    return out


_KEYS = ("id", "path", "lane", "type", "card_id", "date", "claim", "body", "current", "superseded", "keys")
COS_MIN = 0.42  # a note is kept if its meaning is this close to the question ...
COVER = 0.8  # ... or this share of the question's words is literally in it (an invented name never is)
KW_WEIGHT = 0.06
# ponytail: measured with mdbr-leaf-ir: notes that share only the name scored 0.46-0.53, real answers 0.58-0.59
NAME_COS = 0.55  # a note naming the asked subject but no other asked word must mean this much; retune on drift


def _boost(score, here, glob):
    # additive: a note of this project beats a better global one only by a hair; x1.5 buried good matches (measured)
    return score + 0.05 if here else score + 0.02 if glob else score


def _text(r, keys=True):
    return f"{r[6]} {r[7]} {r[10] or ''}" if keys else f"{r[6]} {r[7]}"


def _names(con, prompt, ts, fts="fts_k"):
    """Two-word names of query terms next to each other in the prompt ("Heron Analytics") that a live note has, as
    {(a, b): strong}. The prompt writes both words capitalized: mid-sentence is strong, at its start (a verb, "Deploy
    Zebra") is not. So "product analytics" is not one."""
    words = re.findall(r"[a-z0-9]+", prompt.lower())
    out = {}
    for a, b in dict.fromkeys(zip(words, words[1:])):
        if a not in ts or b not in ts or not (a + b).isalpha():
            continue
        name = rf"{a[0].upper()}(?i:{a[1:]})[ \t-]+{b[0].upper()}(?i:{b[1:]})\b"
        strong = re.search(rf"[A-Za-z0-9,;:)][ \t]+{name}", prompt) is not None
        if (strong or re.match(rf"\W*{name}", prompt)) and any(
            _phrase(_norm(" ".join(filter(None, row))), a, b)
            for row in con.execute(
                f"select c.lane, c.claim, c.body, c.keys from {fts} join chunks c on c.id={fts}.rowid where {fts} match ?"
                " and c.current=1 and c.superseded=0 limit 50",
                (f'"{a} {b}"',),
            )
        ):
            out[(a, b)] = strong
    return out


def _norm(text):
    return " " + _NONWORD.sub(" ", text.lower()) + " "


def _phrase(text, a, b):
    """The name in a normalized text, word next to word: the first on the stem _matched uses ("deploy" in "deployed
    zebra"), the second whole or plural, so "heron storage" is not "heron store"."""
    return re.search(rf" {re.escape(_stem(a))}\w* {_whole(b)} ", text) is not None


def _whole(word):
    forms = {word, word + "s", word + "es"} | ({word[:-1]} if re.search(r"[^s]s$", word) and len(word) > 3 else set())
    return "(?:" + "|".join(map(re.escape, sorted(forms))) + ")"


def _naming(con, prompt, ts, state, fts):
    """A prompt that names something ("Heron Analytics"): (strong, look), look(h) giving the note's rank (0: the name
    and another asked word or a close meaning, 1: both words apart and another asked word, 2: the rest, 3: a sibling,
    "Heron ERP") and whether it only names the subject (a near miss). None when nothing is named."""
    names = _names(con, prompt, ts, fts)
    if not names:
        return None
    rest = [] if state else [t for t in ts if not any(t in n for n in names)]
    # and its other forms, whole words ("owns" is "owned"), only to tell a near miss: a word it matches keeps the note
    bases = [
        next((t[: -len(x)] for x in ("ing", "ed", "s") if t.endswith(x) and len(t) - len(x) >= 3), t) for t in rest
    ]
    forms = re.compile(" (?:" + "|".join(rf"{re.escape(b)}(?:s|es|ed|ing)?" for b in bases) + ") ") if rest else None
    after = [(re.compile(rf"\b(?i:{a})[ \t]+([A-Z]\w*)"), b) for a, b in names]

    def look(h):
        # ponytail: one other asked word; half of them dropped real answers in the scale test ("X went back from A
        # to B for the CDN" for "What CDN serves X static assets?"). A common word still slips through.
        text = _norm(f"{h['lane']} {h['claim']} {h['body']} {h['keys'] or ''}")
        answers = not rest or _matched(rest, text) > 0 or bool(forms.search(text))
        answers = answers or (h.get("cos") or 0) >= NAME_COS
        named = any(_phrase(text, a, b) for a, b in names)
        both = named or any(_matched([a, b], text) == 2 for a, b in names)
        sibling = not named and any(
            w.lower() not in ts and not re.fullmatch(_whole(b), w.lower())
            for pat, b in after
            for w in pat.findall(f"{h['claim']}\n{h['body']}")
        )
        return (0 if named and answers else 3 if sibling else 1 if both and answers else 2), both and not answers

    return any(names.values()), look


def _blend(con, rows, ts, vec, lane, skip, where, keys):
    """Meaning (cosine) plus a small keyword term; rows are the keyword hits, vec is [(sha, cosine)] from vectors.ask.
    No subject word (ts empty, a bare "what is the status?"): only real cosine matches of this lane and global."""
    cos = dict(vec)
    seen = {r[0] for r in rows}
    extra = [s for s in cos if s not in seen]
    if extra:
        marks = ",".join("?" * len(extra))
        rows = rows + [
            r + (0.0,) for r in con.execute(f"select {_COLS} from chunks c where c.sha in ({marks}) {where}", extra)
        ]
    best = max((r[11] for r in rows), default=0) or 1.0
    low = min(cos.values(), default=0.0)  # a note with a vector, but outside the best 50, is no closer than the 50th
    rest = [r[0] for r in rows if r[0] not in cos]
    try:
        marks = ",".join("?" * len(rest))
        embedded = {
            s
            for (s,) in con.execute(
                f"select sha from embeddings where model=? and sha in ({marks})", [vectors.MODEL, *rest]
            )
        }
    except sqlite3.Error:
        embedded = set()
    hits = []
    for r in rows:
        c = cos.get(r[0])
        if r[4] and r[4] in skip:
            continue
        if not ts:
            if c is None or c < COS_MIN or r[2] not in (lane, store.GLOBAL):
                continue
        elif c is None and r[0] not in embedded:  # not embedded yet: today's keyword rule, so recall never drops
            matched = _matched(ts, _text(r, keys))
            if not _relevant(matched, len(ts), r[11]):
                continue
            c = COS_MIN  # ranks as if on the keep line: higher buried vector matches in the half-built measurement
        elif (c is None or c < COS_MIN) and _matched(ts, _text(r, keys)) < COVER * len(ts):
            continue
        score = (low if c is None else c) + KW_WEIGHT * r[11] / best
        score = _boost(score, bool(lane) and r[2] == lane, r[2] == store.GLOBAL)
        hits.append({**dict(zip(_KEYS, r)), "score": score, "cos": cos.get(r[0])})
    hits.sort(key=lambda h: -h["score"])
    return hits


def search(
    con, prompt, lane=None, k=6, include_old=False, state=None, skip=None, semantic=True, unknown=False, _main=None
):
    """state: newest first instead of best match (default: decided from the prompt). skip: card id(s) to leave out.
    semantic: also ask the vector process (if `mememo vectors on`); a state question only when its own path found nothing.
    unknown: a prompt, not a lookup: a name it writes mid-sentence whose every note only names it, each by meaning too
    far off, gets the rules alone. _main: a list that gets what origin/main's pipeline alone returns.
    Each hit main returns carries "main", its place there, so recall_block can show it as main does.
    """
    skip = {skip} if isinstance(skip, str) else set(skip or ())
    state = is_state(prompt) if state is None else state
    vec, fallback, kept = None, False, []
    if state and semantic and not include_old:  # the newest-note path stays; only an empty answer may ask by meaning
        main = []  # main asks by meaning when its own newest-note answer is empty, so this one does too
        kept = search(con, prompt, lane, k, include_old, True, skip, semantic=False, unknown=unknown, _main=main)
        vec = None if main else vectors.lookup(prompt)
        if main or vec is None:
            if _main is not None:
                _main += main
            return kept
        state, fallback = False, True
    df = {}
    ts = terms(prompt, _STATE_WORDS if state or fallback else frozenset(), con, df)
    rare = [t for t in ts if 0 < df.get(t, 0) <= RARE_DOCS]  # long prompts only: a name few notes have counts twice
    if vec is None and ts and semantic and not state and not include_old:
        vec = vectors.lookup(prompt)
    where = "and c.current=1 and c.superseded=0"
    if include_old:  # relinking a card re-indexes it; do not also list the same text as deleted
        where = (
            "and (c.current=1 or not exists (select 1 from chunks n where n.card_id=c.card_id and n.current=1"
            " and n.claim=c.claim and n.body=c.body))"
        )
    hide = sorted(i for i in skip if re.fullmatch(r"m-[0-9a-z]+", i))  # left out before any limit; ids, never text
    if hide:
        where += f" and coalesce(c.card_id, '') not in ({', '.join(repr(i) for i in hide)})"
    if not (ts or state and lane or fallback):
        return []
    keyed = index.fts(con)
    naming = _naming(con, prompt, ts, state, keyed)

    def prefer(hits, picked):
        """The best note naming the subject joins picked if missing; notes about the subject go first."""
        if not naming:
            return picked
        best = next((h for h in hits if naming[1](h)[0] == 0), None)
        return order(picked + ([best] if best is not None and all(h is not best for h in picked) else []))

    def order(picked):
        if not naming:
            return picked
        # asked by meaning for the current state: main's order stands, a sibling ("Heron ERP") still goes last
        return sorted(picked, key=lambda h: naming[1](h)[0] == 3 if fallback else naming[1](h)[0])

    def run(own):
        """own=False is origin/main's pipeline exactly: claim and body only, nothing added or reordered. own=True also
        matches keys and puts the subject's notes first."""
        if ts:
            fts, weights = (keyed, "4.0, 1.0, 4.0") if own else ("fts", "4.0, 1.0")
            order = "c.date desc, c.card_id desc limit 1000" if state else f"bm25({fts}, {weights}) limit 60"
            rows = con.execute(
                f"select {_COLS}, -bm25({fts}, {weights}) from {fts} join chunks c on c.id={fts}.rowid"
                f" where {fts} match ? {where} order by {order}",
                (" OR ".join(f'"{f}"' for t in ts for f in _forms(t)),),
            ).fetchall()
        elif state and lane:  # "where did we stop?" names no subject: it means this project
            rows = con.execute(
                f"select {_COLS}, 1.0 from chunks c where c.lane=? and c.type='project' {where}"
                " order by c.date desc, c.card_id desc limit 60",
                (lane,),
            ).fetchall()
        else:  # nothing but state words: ask by meaning alone
            rows = []
        if vec is not None:
            hits = _blend(con, rows, ts, vec, lane, skip, where, own)
            return prefer(hits, _take(hits, k)) if own else _take(hits, k)
        hits = []
        for r in rows:
            if r[4] and r[4] in skip:
                continue
            text = f"{r[1]} {_text(r, own)}" if state else _text(r, own)
            # a rare word in the claim or keys names the subject: it counts twice, never alone
            m = _matched(ts, text)
            if ts and not _relevant(m + (m > 1) * _matched(rare, f"{r[6]} {r[10] or ''}"), len(ts), r[11]):
                continue
            mult = 1.5 if lane and r[2] == lane else 1.2 if r[2] == store.GLOBAL else 1.0
            hits.append({**dict(zip(_KEYS, r)), "score": r[11] * mult})
        hits.sort(key=lambda h: -h["score"])
        if not state:
            return prefer(hits, _take(hits, k, floor=0.5)) if own else _take(hits, k, floor=0.5)
        # Rules do not go stale with age, so they keep their own places and cannot be crowded out by recent notes.
        every = _newest_first([h for h in hits if h["type"] not in _RULES], ts)
        # a passing mention in some other project's note is not the subject
        notes = [
            h for h in every if _matched(ts, f"{h['path']} {h['claim']} {(h['keys'] or '') if own else ''}")
        ] or every
        rules = _take([h for h in hits if h["type"] in _RULES], min(max(1, k // 3), k - bool(notes)), floor=0.5)
        top = _take(notes, k - len(rules))
        # Only the first three are shown in full: the newest, this project's own ("CI status" matches every project), a rule.
        here = next((h for h in notes + every if lane and h["lane"] == lane), None)
        if here and here not in top[:2]:
            top = [h for h in top if h is not here]
            top = (top[:1] + [here] + top[1:])[: k - len(rules)]
        if own:  # the newest note about the subject ("version" beside "Pelican CRM") leads, added if left out
            lead = next(iter(_subject(notes, ts)), None)
            top = prefer(every, [lead] + [h for h in top if h is not lead] if lead else top)
        return top[:2] + rules[:1] + top[2:] + rules[1:]

    # What origin/main returns always stays; at most two more of this pipeline's picks join it, ordered by this one.
    plain, own = run(False), run(True)
    have = {h["id"] for h in plain}
    keep = have | {h["id"] for h in [h for h in own if h["id"] not in have][:2]}
    out = [h for h in own if h["id"] in keep]
    for i, h in enumerate(plain):  # one own left out keeps its place in main's order, so its body is still shown
        if h["id"] not in {h["id"] for h in out}:
            out.insert(i, h)
    out = order(out)
    for i, h in enumerate(plain):
        next(x for x in out if x["id"] == h["id"])["main"] = i
    if _main is not None:
        _main += plain
    if kept:  # main asked by meaning; the newest answer this pipeline found by words leads, within the two extras
        lead = [h for h in kept if h["id"] not in have][:2]
        rest = [h for h in out if h["id"] not in {x["id"] for x in lead}]
        late = {h["id"] for h in [h for h in rest if h["id"] not in have][2 - len(lead) :]}
        out = lead + [h for h in rest if h["id"] not in late]
    notes = [h for h in out if h["type"] not in _RULES]
    # only near misses, each measured by meaning: without a vector a note may still be the answer, so nothing goes
    if unknown and naming and naming[0] and notes and all(naming[1](h)[1] and h.get("cos") is not None for h in notes):
        return [h for h in out if h["type"] in _RULES]
    return out


def _label(h):
    age = _age(h["date"])
    tags = [h["card_id"] or "", h["type"], h["date"] or "undated", f"({age} days old)" if age >= 14 else ""]
    if h.get("superseded"):
        tags.append("SUPERSEDED")
    elif not h.get("current", 1):
        tags.append("DELETED")
    return f"[{' '.join(t for t in tags if t)} | {h['path']}]"


FOCUS_CHARS = 2000  # lines a shown note's file holds that best match the prompt; on top of BUDGET_CHARS
FOCUS_LINE = 300
FOCUS_NOTE = (
    "Lines marked > are picked for sharing words with the prompt, not because they answer it: unless a note states the"
    " answer outright, run a memory search before answering, or without a shell say you are not sure."
)
FOCUS_ROWS = 200
FOCUS_MIN = 2  # asked words a line needs: one-word lines read as answers and stopped the lookup (59 real misses)


def focus(con, hits, prompt):
    """Give each hit "focus": the lines of its whole note (a card's pieces, or every section of a prose file) that match
    the most prompt words, best first, as (line, shown): a line from a section dated other than the hit shows its own
    date. A note's answer often sits in a section that matches fewer words than the one search picked, since the file's
    description and title match every section alike."""
    ts = terms(prompt, _STATE_WORDS if is_state(prompt) else frozenset(), con) if hits else []
    if not ts:
        return
    seen = {}  # sections of one note share its lines: read it once
    for h in hits:
        key = ("card", h["card_id"]) if h.get("card_id") else ("path", h["path"])
        if key in seen:
            h["focus"] = [(x, _focus_line(x, d, h["date"])) for x, d in seen[key]]
            continue
        # ponytail: newest FOCUS_ROWS pieces of a note by date, then id; a journal of thousands of sections cost
        # 600 ms. Scan by match if older sections matter
        if h.get("card_id"):
            rows = con.execute(
                "select body, date from (select id, body, date from chunks where card_id=? and current=1 and superseded=0"
                f" order by coalesce(date, '') desc, id desc limit {FOCUS_ROWS}) order by id",
                (h["card_id"],),
            )
        else:
            rows = con.execute(
                "select body, date from (select id, body, date from chunks where path=? and card_id is null and current=1"
                f" and superseded=0 order by coalesce(date, '') desc, id desc limit {FOCUS_ROWS}) order by id",
                (h["path"],),
            )
        lines = {}
        for b, d in rows:  # a line said again later carries its newest date
            for x in (b or "").splitlines():
                x = x.strip()
                lines[x] = max(lines.get(x) or "", d or "") or None
        scored = [(_matched(ts, x), i, x) for i, x in enumerate(lines) if len(x) >= 20]
        best = sorted((s for s in scored if s[0] >= FOCUS_MIN), key=lambda s: (-s[0], s[1]))
        seen[key] = [(x, lines[x]) for _, _, x in best]
        h["focus"] = [(x, _focus_line(x, d, h["date"])) for x, d in seen[key]]


def _focus_line(x, date, hit_date):
    x = x if len(x) <= FOCUS_LINE else x[: FOCUS_LINE - 3].rsplit(" ", 1)[0] + "..."
    return x if date == hit_date else f"({date or 'undated'}) {x}"


def _add_focus(lines, at, room):
    """Round robin over the shown hits, each taking its best line not in the block yet, while room lasts. Two sections
    of one note share its lines, so the second gets the next one."""
    room -= len(FOCUS_NOTE) + 1
    text = "\n".join(lines)
    left = [(j, [f for f in h.get("focus") or () if f[0] not in text]) for h, j in at]
    given = set()
    for _ in range(3):
        for j, f in left:
            while f and f[0][0] in given:
                f.pop(0)
            if f and len(f[0][1]) + 5 <= room:
                x, out = f.pop(0)
                lines[j] += "\n  > " + out
                given.add(x)
                room -= len(out) + 5
    if given:
        lines[1] += " " + FOCUS_NOTE


def recall_block(hits, budget=BUDGET_CHARS, shown=None, full=None, base=None, again=(), limit=SESSION_CHARS):
    """Top 3 with verbatim body, the rest as claim lines; never cut a body mid-way. One that does not fit is left out,
    not the ones after it. What origin/main would show of the hits it returns (marked "main") is budgeted first, as
    main shows it; the rest gets what is left. shown: a list that gets the hits put in the block; full: those with a body.
    base: what main would show from, when that is not the main-marked hits (a session that hides notes shown before).
    again: ids shown before as their claim alone; one of them main does not show here is left out unless its body fits.
    limit: chars the whole block may take, focus lines included (the hook adds live-git output beside it).
    """
    if base is None:
        base = (
            sorted((h for h in hits if "main" in h), key=lambda h: h["main"])
            if any("main" in h for h in hits)
            else hits
        )
    planned, used = {}, 0
    for i, h in enumerate(base):
        entry = f"{_label(h)} {h['claim']}"
        if i < 3 and h["body"] and used + len(entry) + len(h["body"]) <= budget:
            entry += "\n" + h["body"]
        if used + len(entry) > budget:
            break
        planned[h["id"]] = entry
        used += len(entry)
    here = {h["id"] for h in hits}
    used -= sum(len(e) for i, e in planned.items() if i not in here)  # shown earlier in the session: room for the rest
    lines, at = ["<mememo-recall>", HEADER], []
    for i, h in enumerate(hits):
        entry = planned.get(h["id"])
        if entry is None:
            entry = f"{_label(h)} {h['claim']}"
            if i < 3 and h["body"] and used + len(entry) + len(h["body"]) <= budget:
                entry += "\n" + h["body"]
            if used + len(entry) > budget or (h["id"] in again and "\n" not in entry):
                continue
            used += len(entry)
        elif i < 3 and h["body"] and "\n" not in entry and used + 1 + len(h["body"]) <= budget:
            entry += "\n" + h["body"]
            used += 1 + len(h["body"])
        lines.append(entry)
        at.append((h, len(lines) - 1))
        if shown is not None:
            shown.append(h)
        if full is not None and "\n" in entry:
            full.append(h)
    _add_focus(lines, at, min(FOCUS_CHARS, limit - len("\n".join(lines)) - len("\n</mememo-recall>")))
    return "\n".join([*lines, "</mememo-recall>"]) if len(lines) > 2 else ""


PROTOCOL = """Persistent memory is mememo (replaces auto memory; MEMORY.md is unused). Current lane: {lane}.
Notes arrive per prompt in <mememo-recall>. Explicit lookup: `{cmd} search "<query>"`; full file or card: `{cmd} show <card id or path>`. No shell tool: never write a command or tool call as text; answer from the notes or say UNKNOWN.
Save durable knowledge (corrections, preferences, decisions, non-obvious outcomes, project state) via Bash (PowerShell: prefix `& `):
  {cmd} add --type feedback|user|project|reference --topic <slug> --claim "<one factual sentence>" --body "<verbatim: exact commands, paths, versions, why>" --keys "<subject>, <attribute>, <words a question may use>" [--lane global (user-wide)|here (project)] [--supersedes <card id or path>] [--src <file or commit>] [--pin]
Body: only what was said or seen (quote the user, exact values).
--pin: loaded every session. Pin never-break rules and current state (release, dates, branches); a --supersedes version takes the pin. Say you searched only after running search; cite the id.
Search first; for an older version's card pass --supersedes <its id, else path; comma-separated> and copy its still-true facts (superseded ones leave recall). Reusing the first two keys `search` shows on a non-rule card of your type and lane whose body only restates its claim replaces it (--no-supersede keeps both); a side note gets its own attribute. If add lists one yours replaces, run `{cmd} supersede <new id> <old id or path>`. Never delete memory files or store secrets."""


def base_python(windowed=False):
    """The real interpreter, not a venv redirector or .exe shim (each adds 100 ms to seconds on Windows)."""
    exe = getattr(sys, "_base_executable", None) or sys.executable
    d = os.path.dirname(exe)
    name = ("pythonw.exe" if windowed else "python.exe") if os.name == "nt" else os.path.basename(exe)
    return os.path.join(d, name).replace("\\", "/") if os.path.exists(os.path.join(d, name)) else exe


def cli_command(home=None):
    hook = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hook.py").replace("\\", "/")
    return f'"{base_python()}" -I -S "{hook}"' + (f' --home "{home}"' if home else binding.argument())


_VALUE = re.compile(
    r"(?<![\w-])-?(?:[a-z]{0,3}\d+(?:\.\d+)+(?:[-.]?[a-z]+(?:\.?\d+)?)?|v?\d+(?:[.,:/]\d+)*(?:-\d+(?:[.,:/]\d+)*)*[a-z%]{0,4})"
    r"(?![\w-])"
)


def shape(claim):
    """A claim with its values (numbers, versions, dates) blanked: "svc1 port is 5433" and "... is 6543" match.
    Names keep their digits ("svc1", "ABC-123"): two tickets are two things, not two versions of one."""
    return " ".join(_VALUE.sub("#", claim.lower()).split())


def _pin_line(type_, date, claim, age="", cid="", more=False):
    """A rule is its claim; a fact carries its date (and age), since the newest date wins, and its id, since facts get
    superseded. more: the card has detail beyond its claim, so the line points at it."""
    notes = [] if type_ in _RULES else [date or "undated", age, "" if more else cid]
    notes.append(f"details: show {cid}" if more else "")
    notes = ", ".join(filter(None, notes))
    return f"- {claim} ({notes})" if notes else f"- {claim}"


_PIN_NOTE = (
    "These hold even when a request assumes otherwise: if one conflicts with what is asked, say so before acting."
)
_PIN_HEADS = 192 + len(_PIN_NOTE)  # the block's tags, the note, two section titles and the line saying what was cut
_NEW_ID = "m-" + "0" * 21  # store.new_id's length, for a card not written yet


def _detailed(con, ids):
    """The ids among these whose card says more than its claim."""
    if not ids:
        return set()
    rows = con.execute(
        f"select card_id, claim, body from chunks where current=1 and card_id in ({','.join('?' * len(ids))})",
        list(ids),
    )
    return {c for c, t, b in rows if not index._bare(t, b or "")}


def pins_used(con, lane, replaced=()):
    """Chars the pins shown with lane take; a global pin shows in every lane, so global counts its fullest lane."""
    lanes = [lane]
    if lane == store.GLOBAL:
        lanes += [r[0] for r in con.execute("select distinct lane from chunks where pinned=1 and current=1")]
    used = 0
    for x in lanes:
        rows = [r for r in index.pins(con, x) if r[0] not in replaced]
        more = _detailed(con, [r[0] for r in rows])
        used = max(used, sum(pin_cost(c, t, i in more, i) for i, t, d, c in rows))
    return _PIN_HEADS + used


def pin_room(con, lane, claim, replaced=(), type_="project", more=True, cid=_NEW_ID):
    """Does one more pinned line fit, counting the pins it replaces as gone?"""
    return pins_used(con, lane, replaced) + pin_cost(claim, type_, more, cid) <= pin_limit()


_LANE_ROOM = 120  # a lane name's length in the protocol head, at most


def _head(lane, cmd):
    return f"<mememo>\n{PROTOCOL.format(lane=lane, cmd=cmd)}\nMemory index (rules first, then this lane, then recent):"


def _room(cmd):
    return SESSION_CHARS - 230 - len(cmd) - 100  # the capture notice; the index cut line and closing tag


def pin_limit():
    """PIN_CHARS, less what a long install command takes: the protocol and capture notice repeat it. Counted with
    --home, as a hook bound to a home writes it, so a CLI or worker run never admits a pin session start cuts."""
    cmd = cli_command(store.home())
    return max(0, min(PIN_CHARS, _room(cmd) - len(_head("x" * _LANE_ROOM, cmd))))


def pin_cost(claim, type_="project", more=False, cid=_NEW_ID):
    """What a pinned line can take: "- ", for a fact " (2026-12-25, check: 99999 days old, <id>)", details, newline."""
    show = len("details: show ") if more else 0
    if type_ in _RULES:
        return len(claim) + 3 + (show + len(cid) + 3 if more else 0)
    return len(claim) + 39 + 2 + len(cid) + show  # 39: an age up to 99999 days


def pinned_block(con, lane, today=None, limit=PIN_CHARS):
    """Every live pinned note of lane and global, rules first, then facts newest first: what must load every session.
    A card with more than its claim names its id, so the detail is one `show` away."""
    rows = index.pins(con, lane)
    if not rows or limit <= _PIN_HEADS:
        return "", set()
    today = datetime.date.fromisoformat(today) if today else datetime.date.today()
    more = _detailed(con, [r[0] for r in rows])
    rules, facts, used, ids = [], [], 0, set()
    for n, (cid, type_, date, claim) in enumerate(rows):
        age = ""
        if type_ not in _RULES and date:
            try:
                days = (today - datetime.date.fromisoformat(date[:10])).days
                age = f"check: {days} days old" if days > STALE_DAYS else ""
            except ValueError:
                pass
        line = _pin_line(type_, date, claim, age, cid, cid in more)
        if used + len(line) + 1 > limit - _PIN_HEADS:
            facts.append(f"(+{len(rows) - n} pinned notes not shown: over {limit} chars; list them: notes --pinned)")
            break
        (rules if type_ in _RULES else facts).append(line)
        ids.add(cid)
        used += len(line) + 1
    out = ["<mememo-pinned>", _PIN_NOTE]
    out += ["Rules that always apply:", *rules] if rules else []
    out += ["Current state, newest first (the newest date wins):", *facts] if facts else []
    return "\n".join([*out, "</mememo-pinned>"]), ids


def digest(con, lane, budget=8000, shown=None):
    """shown: a set that gets the ids of the pinned notes it shows."""
    cmd = cli_command()
    head = _head(lane, cmd)
    pinned, pin_ids = pinned_block(con, lane, limit=min(pin_limit(), _room(cmd) - len(head)))  # a lane past _LANE_ROOM
    if shown is not None:
        shown |= pin_ids
    budget = min(budget, _room(cmd) - len(pinned))
    # A file's description is its first claim; show its newest live card unless its prose is newer, and nothing once every note in it is replaced.
    rows = con.execute(
        "select f.path, f.lane, f.type, coalesce((select claim from chunks where path=f.path and current=1 and superseded=0"
        " and card_id is not null and date >= coalesce((select max(date) from chunks where path=f.path and current=1"
        " and superseded=0 and card_id is null), '') order by date desc, card_id desc limit 1), f.description),"
        " (select max(date) from chunks where path=f.path and current=1 and superseded=0) as newest from files f"
        " where exists (select 1 from chunks where path=f.path and current=1 and superseded=0)"
        " or not exists (select 1 from chunks where path=f.path and current=1) order by"
        " case when f.type in ('feedback','user') and f.lane in (?, 'global') then 0 when f.lane=? then 1"
        " when f.type in ('feedback','user') then 3 else 2 end, newest desc, f.mtime desc",
        (lane, lane),
    ).fetchall()
    lines, used, cut = [], len(head), False
    for path, _, type_, desc, _ in rows:
        line = f"- [{type_}] {path}: {desc}"
        if used + len(line) > budget:
            lines.append(f"(+{len(rows) - len(lines)} more files; surfaced per prompt or via mememo search)")
            cut = True
            break
        lines.append(line)
        used += len(line) + 1
    # A small memory is shown whole, every live note, like a native memory file; search matters once it outgrows that.
    notes = con.execute(
        "select path, type, date, claim, card_id from chunks where current=1 and superseded=0 and lane in (?, 'global')"
        " and card_id is not null order by date desc, card_id desc",
        (lane,),
    ).fetchall()
    shown = {(r[0], r[3]) for r in rows}
    notes = [n for n in notes if n[4] not in pin_ids]
    whole = list(dict.fromkeys(f"- [{t} {d or 'undated'}] {c}" for p, t, d, c, _ in notes if (p, c) not in shown))
    title = "All other live notes (newest first):"
    if whole and not cut and used + len(title) + 1 + sum(len(x) + 1 for x in whole) <= budget:
        lines += [title, *whole]
    return "\n".join(filter(None, [pinned, "\n".join([head, *lines, "</mememo>"])]))
