"""Memory files: paths, lanes, frontmatter, cards, secrets. Stdlib only (hook path)."""

import binascii
import contextlib
import errno
import hashlib
import os
import re
import secrets
import sys
import time

GLOBAL = "global"
TYPES = ("user", "feedback", "project", "reference")
KEYS_MAX = 200

_HEAD = re.compile(r"^#{1,3}\s+(.+?)\s*$")
_META = re.compile(r"^id:\s*(m-[0-9a-z]+)\s*(.*)$")
_PASS = r"(?:passwords?|passwd|pwd)"
_KEY = r"(?:secret|token|api_?key|access_?key|private_?key)"
_VALUE = r"(?:(?=[^\s\"'`]{0,200}\d)[^\s\"'`,;<>${}()*]{6,}|[^\s\"'`,;<>${}()*]{16,})"
_PLAIN = r"(?![\d.,:/TZ-]+(?:[\s)\"'`,;]|$))"  # a count, date or time: "max_token: 128000"
_NOT_VAR = r"(?!\$(?:[A-Z_][A-Z0-9_]*'|[{(]))"  # '$PASS' and '${x}' are placeholders, '$ecret' is a password
_FAKE = r"<[^<>\n]{1,60}>|(?i:required|optional|string|change[-_]?me|password|passwd|pass|secret|example|x+|\*+|\.+)"
_REAL = rf"(?!(?:{_FAKE})(?:[\s\"']|\Z))"
_REAL_QUOTED = rf"(?!(?:{_FAKE})(?:[\"']|\Z))"  # "secret" is a placeholder, "secret garden" is a password
_BASIC = re.compile(r"(?i)\bAuthorization[\"']?\s{0,9}[:=]\s{0,9}[\"']?Basic\s{1,9}([A-Za-z0-9+/]{4,}={0,2})")
_SECRETS = [
    re.compile(p)
    for p in (
        r"AKIA[0-9A-Z]{16}",
        r"gh[pousr]_[A-Za-z0-9]{36}",
        r"xox[baprs]-[0-9]{10,13}-[0-9]{10,13}-[A-Za-z0-9]{24,}",
        # through its END line, or over the base64 lines of a cut-off key; a bare header in prose hides nothing else
        r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----(?:(?:(?!-----BEGIN)[\s\S]){0,20000}?"
        r"-----END [A-Z ]{0,30}PRIVATE KEY(?: BLOCK)?-----"
        r"|(?:\s+(?:Proc-Type|DEK-Info):\s*\S+|\s+(?:Version|Comment):[^\n]{0,80})*"
        r"(?:\s+[A-Za-z0-9+/=]{16,})+(?:\s+[A-Za-z0-9+/=]+\Z)?)?",
        r"\bxapp-[A-Za-z0-9-]{20,}",
        r"github_pat_[A-Za-z0-9_]{20,}",
        r"glpat-[A-Za-z0-9_-]{20,}",
        r"\bhf_[A-Za-z0-9]{30,}",
        r"hooks\.slack\.com/services/[A-Za-z0-9/]{20,}",
        rf"\bcurl\b[^\n]{{0,300}}?\s(?:-[A-Za-z]{{0,8}}u|--user)[ =]?"
        rf"(?:'[^':\n]{{1,100}}:{_NOT_VAR}{_REAL_QUOTED}[^'\n]{{3,}}'?|\"[^\":\n]{{1,100}}:(?!\$){_REAL_QUOTED}[^\"\n]{{3,}}\"?"
        rf"|[^\s:\"']{{1,100}}:(?!\$){_REAL}[^\s\"']{{3,}})",
        rf"(?i:password)\s{{0,9}}=\s{{0,9}}"
        rf"(?:\"(?!\$){_REAL_QUOTED}[^\"\n]{{6,200}}\"|'{_NOT_VAR}{_REAL_QUOTED}[^'\n]{{6,200}}')",
        r"://[^\s:/@]{0,200}:[^\s@/]{1,200}@\S+",
        r"(?i)(?:mysql|postgres(?:ql)?|mongodb)(?:\+\w{1,20})?://[^\s:/]{0,200}:[^\s@]{1,200}@\S+",
        r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
        r"(?i)(?:api[_-]?key|secret|token|password)\s*[=:]\s*[\"']?[A-Za-z0-9_\-/+=]{20,}",
        r"sk-ant-[A-Za-z0-9_-]{20,}",
        r"sk-proj-[A-Za-z0-9_-]{20,}",
        r"\bsk-[A-Za-z0-9_-]{32,}",
        r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*",
        r"AIza[0-9A-Za-z_-]{35}",
        r"\b[sr]k_(?:live|test)_[0-9A-Za-z]{16,}",
        r"\bnpm_[A-Za-z0-9]{36}",
        # NAME_PASS=..., password: ...: a value with a digit, or a long one; "token: see the README" is prose
        rf"(?:PASS|PWD)[A-Z0-9_]{{0,40}}\s{{0,9}}=\s{{0,9}}[\"']?{_VALUE}",
        rf"{_KEY.upper()}[A-Z0-9_]{{0,40}}\s{{0,9}}=\s{{0,9}}[\"']?{_PLAIN}{_VALUE}",
        rf"(?i){_PASS}\b[\"']?\s{{0,9}}[=:]\s{{0,9}}[\"']?{_VALUE}",
        rf"(?i){_KEY}\b[\"']?\s{{0,9}}[=:]\s{{0,9}}[\"']?{_PLAIN}{_VALUE}",
    )
]


def default_home():
    return os.path.join(os.path.expanduser("~"), ".mememo")


def home():
    return os.environ.get("MEMEMO_HOME") or default_home()


def which(name):
    """A program from PATH, never from the current folder: Windows looks there first, and a project may hold a planted
    git.exe. Not shutil.which: it does the same, and before 3.12 ignores PATHEXT for a full path."""
    exts = (
        [e.lower() for e in (os.environ.get("PATHEXT") or ".exe;.cmd;.bat").split(";") if e]
        if os.name == "nt"
        else [""]
    )
    here = os.path.realpath(os.getcwd())
    for d in os.environ.get("PATH", "").split(os.pathsep):
        d = d.strip('"')
        if not os.path.isabs(d) or os.path.normcase(os.path.realpath(d)) == os.path.normcase(here):
            continue
        for ext in exts:
            found = os.path.join(d, name + ext)
            if os.path.isfile(found) and os.access(found, os.X_OK):
                return found
    return None


def mem_root():
    return os.path.join(home(), "memory")


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "notes"


LANE_RE = re.compile(r"(global|repos/[a-z0-9._-]+/[a-z0-9._-]+|dirs/[a-z0-9-]+)")


def valid_lane(lane):
    """A lane is a safe relative folder: "." and ".." (alone or dotted) would climb out of the memory folder."""
    return bool(LANE_RE.fullmatch(lane)) and not any(set(part) <= {"."} for part in lane.split("/"))


def _dir_lane(d):
    tail = "-".join(os.path.normpath(d).replace("\\", "/").split("/")[-2:])
    return f"dirs/{slug(tail)[:40]}-{hashlib.sha256(os.path.normcase(d).encode()).hexdigest()[:8]}"


def normalize_remote(url):
    url = url.strip()
    m = re.match(r"^[^@/]+@[^:/]+:(.+)$", url)  # scp-style git@host:owner/repo
    path = m.group(1) if m else re.sub(r"^[a-z+]+://(?:[^@/]+@)?[^/]+/", "", url)
    parts = [p for p in re.sub(r"\.git/?$", "", path).split("/") if p]
    return "/".join(parts[-2:]).lower() if len(parts) >= 2 else None


def on_share(path):
    """A path on another machine: Windows signs in there as soon as it is opened."""
    return path.strip().replace("\\", "/").startswith("//")


def git_dirs(git):
    """(git dir, common dir) of a checkout, or None when its files point to a network share it is not on itself."""
    gitdir = common = git
    if os.path.isfile(git):
        to = read_text(git).split("gitdir:", 1)[-1].strip()
        if on_share(to) and not on_share(git):
            return None
        gitdir = common = os.path.join(os.path.dirname(git), to)
    pointer = os.path.join(gitdir, "commondir")
    if os.path.isfile(pointer):
        to = read_text(pointer).strip()
        if on_share(to) and not on_share(git):
            return None
        common = os.path.normpath(os.path.join(gitdir, to))
    return gitdir, common


def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def git_config(git):
    """The text of a checkout's own git config (never read by git here), or ''."""
    dirs = git_dirs(git)
    return read_text(os.path.join(dirs[1], "config")) if dirs else ""


def _origin_url(git):
    m = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)', git_config(git))
    return m.group(1) if m else None


def repo_root(cwd):
    """The git checkout around cwd, or None."""
    d = os.path.abspath(cwd or os.getcwd())
    while not os.path.exists(os.path.join(d, ".git")):
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent
    return d


def lane_for(cwd):
    """repos/<owner>/<repo> for a git checkout with an origin, else dirs/<slug>."""
    root = repo_root(cwd)
    if not root:
        return _dir_lane(os.path.abspath(cwd or os.getcwd()))
    name = normalize_remote(_origin_url(os.path.join(root, ".git")) or "")
    return "repos/" + name if name and valid_lane("repos/" + name) else _dir_lane(root)


def parse_frontmatter(text):
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    meta = {}
    for line in text[3:end].splitlines():
        m = re.match(r"^\s*([A-Za-z_]+):\s*(.*?)\s*$", line)
        if m and m.group(2):
            meta.setdefault(m.group(1), m.group(2).strip("\"'"))
    return meta, text[end + 4 :].lstrip("\n")


def _pack(text, size=700):
    out, buf = [], ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if buf and len(buf) + len(para) > size:
            out.append(buf)
            buf = ""
        buf = f"{buf}\n\n{para}" if buf else para
    if buf:
        out.append(buf)
    return out


def chunks(path, text):
    """Yield dicts: claim, body, card_id, date, supersedes, src, keys. Cards stay whole; prose packs to ~700 chars."""
    meta, body = parse_frontmatter(text)
    desc = meta.get("description", "")
    stem = os.path.splitext(os.path.basename(path))[0].replace("_", " ").replace("-", " ")
    # A card is "## claim" directly followed by an "id: m-..." line; headings inside a card body stay in the body.
    sections, heading, lines, in_card = [], "", [], False
    rows = body.splitlines()
    for i, line in enumerate(rows):
        m = _HEAD.match(line)
        starts_card = bool(m) and i + 1 < len(rows) and bool(_META.match(rows[i + 1].strip()))
        if m and (starts_card or not in_card):
            sections.append((heading, "\n".join(lines)))
            heading, lines, in_card = m.group(1), [], starts_card
        else:
            lines.append(line)
    sections.append((heading, "\n".join(lines)))
    for heading, sec in sections:
        first, _, rest = sec.lstrip("\n").partition("\n")
        m = _META.match(first.strip())
        if m:
            fields = dict(re.findall(r"\|\s*([a-z_]+):\s*([^|]+?)\s*(?=\||$)", m.group(2)))
            card = {
                "card_id": m.group(1),
                "date": fields.get("date"),
                "supersedes": fields.get("supersedes"),
                "src": fields.get("src"),
                "keys": clean_keys(fields.get("keys")),
                "type": next((t for t in TYPES if t == (fields.get("type") or "").casefold()), None),
                "pin": fields.get("pin") == "yes",
            }
            for part in _pack(rest, 1400):
                yield {"claim": heading, "body": part, **card}
            if not rest.strip():
                yield {"claim": heading, "body": "", **card}
            continue
        claim = f"{stem}: {desc}" + (f" / {heading}" if heading else "")
        for part in _pack(sec):
            yield {
                "claim": claim,
                "body": part,
                "card_id": None,
                "date": None,
                "supersedes": None,
                "src": None,
                "keys": None,
                "pin": False,
                "heading": heading,
            }


def _is_basic(m):
    """Basic credentials are base64 of user:password; "Basic Authentication" is prose."""
    try:
        return b":" in binascii.a2b_base64(m[1].rstrip("=") + "=" * (-len(m[1].rstrip("=")) % 4))
    except ValueError:
        return False


def find_secret(text):
    for rx in _SECRETS:
        m = rx.search(text)
        if m:
            return m.group(0)
    return next((m.group(0) for m in _BASIC.finditer(text) if _is_basic(m)), None)


def redact(text):
    for rx in _SECRETS:
        text = rx.sub("[REDACTED]", text)
    return _BASIC.sub(lambda m: "[REDACTED]" if _is_basic(m) else m.group(0), text)


def refs(supersedes):
    """Card ids and memory file paths in a supersedes field."""
    return [r.strip() for r in (supersedes or "").split(",") if r.strip()]


_last_id = 0


def new_id(at=None):
    """Ids sort by creation, or by at (epoch seconds) for something said earlier. The Windows clock can stand still for
    15 ms, so never reuse a tick."""
    global _last_id
    if at is None:
        tick = _last_id = max(time.time_ns() // 1000, _last_id + 1)
    else:
        tick = int(at * 1e6)
    return "m-" + format(tick, "x") + secrets.token_hex(4)


def made_at(card_id):
    """Epoch seconds a card id stands for, or None for an id written by hand."""
    m = re.fullmatch(r"m-([0-9a-f]{13})[0-9a-f]{8}", card_id)
    return int(m[1], 16) / 1e6 if m else None


def clean_keys(keys):
    """Search keys as one line: case-folded, comma-separated, no "|" (it ends the field), at most KEYS_MAX characters
    of whole keys. Repeats stay: dropping one would shift the attribute ("a, a, b")."""
    out = ""
    for k in filter(None, (" ".join(k.replace("|", " ").split()).casefold() for k in (keys or "").split(","))):
        if len(out) + len(k) + 2 > KEYS_MAX:
            if ", " not in out:  # skipping the subject or the attribute would shift the slot
                break
            continue
        out = f"{out}, {k}" if out else k
    return out or None


def slot(keys):
    """The first two keys, subject and attribute, name the fact a card states; None without both."""
    ks = (clean_keys(keys) or "").split(", ")
    return tuple(ks[:2]) if len(ks) >= 2 else None


def add_card(lane, topic, type_, claim, body, supersedes=None, src=None, at=None, keys=None, pin=False):
    """Append a card to <lane>/<topic>.md, creating it with frontmatter. at: when it was said, default now.
    keys: search words beside the claim, the first two its subject and attribute. pin: loaded at every session start.
    Returns (card_id, path)."""
    claim = " ".join(claim.split())
    keys = clean_keys(keys)
    if not claim:
        raise ValueError("claim is required")
    if type_ not in TYPES:
        raise ValueError(f"type must be one of {TYPES}")
    hit = find_secret(f"{claim}\n{body}\n{keys or ''}")
    if hit:
        raise ValueError(f"refusing to store a secret-looking value: {hit[:12]}...")
    if not valid_lane(lane):
        raise ValueError(f"invalid lane {lane!r}: use global, repos/<owner>/<repo> or dirs/<slug>")
    path = os.path.join(mem_root(), *lane.split("/"), slug(topic) + ".md")
    root = os.path.realpath(mem_root())
    if os.path.commonpath([root, os.path.realpath(path)]) != root:  # e.g. a symlinked lane folder
        raise ValueError(f"lane {lane!r} points outside the memory folder")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cid = new_id(at)
    meta = f"id: {cid} | date: {time.strftime('%Y-%m-%d', time.localtime(at))}"
    meta += f" | supersedes: {supersedes}" if supersedes else ""
    meta += f" | src: {src}" if src else ""
    meta += f" | keys: {keys}" if keys else ""
    meta += " | pin: yes" if pin else ""
    with _locked(path):
        new = not os.path.exists(path)
        if not new:  # a card of another type than its file says so, or the index takes the file's type for it
            with open(path, encoding="utf-8") as f:
                have = parse_frontmatter(f.read())[0].get("type")
            meta += f" | type: {type_}" if type_ != (have if have in TYPES else "project") else ""
        card = f"\n## {claim}\n{meta}\n{body.strip()}\n"
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            if new:
                f.write(f"---\nname: {slug(topic)}\ndescription: {claim}\nmetadata:\n  type: {type_}\n---\n")
            f.write(card)
    return cid, path


def _edit_meta(path, card_id, edit):
    """Rewrite one card's id line with edit(line) -> line, atomically under the file's lock."""
    if not os.path.exists(path):  # no lock file for a note file that is gone
        raise ValueError(f"no card {card_id} in {path}")
    with _locked(path):
        with open(path, encoding="utf-8", newline="") as f:
            lines = f.read().splitlines(keepends=True)
        for i, line in enumerate(lines):
            m = _META.match(line.strip())
            if not m or m.group(1) != card_id or not i or not _HEAD.match(lines[i - 1].rstrip()):
                continue
            meta = line.rstrip("\r\n")
            lines[i] = edit(meta) + line[len(meta) :]
            tmp = f"{path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write("".join(lines))
            os.replace(tmp, path)
            return
    raise ValueError(f"no card {card_id} in {path}")


def link_supersedes(path, card_id, old, undo=False, pin=False):
    """Add refs to an existing card's supersedes field, or remove them; pin: also pin it, in the same write."""

    def edit(meta):
        found = re.search(r"\s*\|\s*supersedes:\s*([^|]*?)\s*(?=\||$)", meta)
        have = refs(found.group(1)) if found else []
        missing = [r for r in old if r not in have]
        if undo and missing:
            raise ValueError(f"{card_id} does not supersede {', '.join(missing)}")
        keep = [r for r in have if r not in old] if undo else list(dict.fromkeys(have + old))
        field = f" | supersedes: {', '.join(keep)}" if keep else ""
        meta = meta[: found.start()] + field + (" " + meta[found.end() :]).rstrip() if found else meta + field
        return _pinned(meta) if pin else meta

    _edit_meta(path, card_id, edit)


def _pinned(meta, on=True):
    return re.sub(r"\s*\|\s*pin:\s*[^|]*", "", meta).rstrip() + (" | pin: yes" if on else "")


def set_pin(path, card_id, on=True):
    """Pin a card (loaded at every session start) or unpin it."""
    _edit_meta(path, card_id, lambda meta: _pinned(meta, on))


def adding():
    """The lock path that keeps a same-slot check and the card it decides on together, for add and capture alike."""
    os.makedirs(home(), exist_ok=True)
    return os.path.join(home(), "add")


if os.name == "nt":
    import msvcrt

    def _grab(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _drop(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _grab(fd):
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _drop(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)


_BUSY = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK}  # what each OS says while another holds it
KLOCK = ".klock"
_NOLOCK = {errno.ENOLCK, errno.EOPNOTSUPP, errno.ENOTSUP, errno.ENOSYS}  # a filesystem without locks (some NFS, FUSE)


@contextlib.contextmanager
def _locked(path, wait=2.0):
    """Hold a kernel lock on <path>.klock, a file that stays: the OS frees the lock when its holder exits or dies. Not
    <path>.lock, which older builds create and delete: two builds on one home at once are not supported."""
    lock = path + KLOCK
    fd = os.open(lock, os.O_CREAT | os.O_RDWR)
    try:
        deadline, locked = time.monotonic() + wait, True
        while True:
            try:
                _grab(fd)
                break
            except OSError as e:
                if e.errno in _NOLOCK:  # the note matters more than the lock
                    print(f"mememo: no file locks on this filesystem ({e}); writing unlocked", file=sys.stderr)
                    locked = False
                    break
                if e.errno not in _BUSY:
                    raise
                if time.monotonic() > deadline:
                    raise TimeoutError(f"memory file locked: {lock}") from None
                time.sleep(0.01)
        try:
            yield
        finally:
            if locked:
                _drop(fd)
    finally:
        os.close(fd)
