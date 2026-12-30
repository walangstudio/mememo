"""Optional meaning-based search. The hook side (ask, lookup, start) is stdlib only and never loads a model: it talks
to a background process on 127.0.0.1 that holds the embedder. Any failure there means plain keyword search."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from array import array

from . import __version__, index, store

MODEL = "mdbr-leaf-ir-q8@4262131"
REPO = "https://huggingface.co/MongoDB/mdbr-leaf-ir/resolve/4262131b32c3182bd06e67e92ae69d7bd66e0c5c/"
FILES = {  # local name: (sha256, path in the repo)
    "tokenizer.json": ("da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0", "tokenizer.json"),
    "model_quantized.onnx": (
        "8c08cb4ecc00bad721b117a85738c537ceb9b85b3eedc52d9c6906fddaa55718",
        "onnx/model_quantized.onnx",
    ),
    "model_quantized.onnx_data": (
        "e77ea96a124230e23e5bac8e26c3ffe5410154973d8635673fa0220b06c13f8b",
        "onnx/model_quantized.onnx_data",
    ),
}
INSTALL = 'uv tool install --force "mememo[vectors] @ git+https://github.com/walangstudio/mememo"'
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
BUDGET = 0.25  # seconds the hook may spend on the whole lookup
STARTUP_GRACE = 30  # a lock younger than this is a server still loading (or one that just crashed: retry later)
IDLE = 1800
MAX_CLIENTS = 32  # connections served at once; more are dropped, the hook falls back to keywords
MAX_BACKOFF = 300
TABLE = "create table if not exists embeddings(sha text, model text, v blob, primary key(sha, model))"
TOP = 50
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _path(name):
    return os.path.join(store.home(), name)


def _log(line):
    try:
        with open(_path("vectors.log"), "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")
    except OSError:
        pass


def config():
    try:
        with open(_path("vectors.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) and cfg.get("python") and cfg.get("model") else None
    except (OSError, ValueError):
        return None


def _write_private(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # POSIX: owner only; Windows: the profile's ACL
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# ---- protocol: one line each way, "<hmac-sha256 hex> <json>"; the shared secret never crosses the wire ----


def _mac(token, payload):
    import hmac

    return hmac.new(token.encode(), payload, "sha256").hexdigest().encode()


def _frame(token, obj):
    payload = json.dumps(obj, separators=(",", ":")).encode()
    return _mac(token, payload) + b" " + payload + b"\n"


def _unframe(token, line):
    import hmac

    mac, _, payload = line.rstrip(b"\r\n").partition(b" ")
    if not hmac.compare_digest(mac, _mac(token, payload)):
        raise ValueError("bad signature")
    obj = json.loads(payload)
    if not isinstance(obj, dict):
        raise ValueError("not an object")
    return obj


class _Quiet(Exception):
    """A server that is there but slow or outdated: do not start another."""


def _readline(sock, deadline, limit=1 << 20):
    buf = b""
    while not buf.endswith(b"\n"):
        left = deadline - time.monotonic()
        if left <= 0 or len(buf) > limit:
            raise _Quiet("slow")
        sock.settimeout(left)
        try:
            chunk = sock.recv(65536)
        except TimeoutError:
            raise _Quiet("slow") from None
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


def _call(req, budget=BUDGET):
    """The signed reply of the process this home started. Raises on anything unexpected."""
    import _socket  # the bare module: `socket` costs 5 ms more to import and the hook has a budget

    deadline = time.monotonic() + budget
    with open(_path("vectors.run"), encoding="utf-8") as f:
        info = json.load(f)
    token, nonce = info["token"], os.urandom(8).hex()
    s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    try:
        s.settimeout(budget)
        s.connect(("127.0.0.1", int(info["port"])))
        s.sendall(_frame(token, {"v": __version__, "n": nonce, **req}))
        reply = _unframe(token, _readline(s, deadline))
    finally:
        s.close()
    if reply.get("n") != nonce:
        raise ValueError("stale reply")
    if reply.get("err"):
        raise _Quiet(reply["err"])
    return reply


def ask(query, budget=BUDGET):
    """[(chunk sha, cosine)] best first. Never trusts the reply's shape."""
    out = []
    for sha, cos in _call({"q": query[:2000]}, budget)["r"][:TOP]:
        if not (isinstance(sha, str) and len(sha) == 64 and isinstance(cos, (int, float)) and -1 <= cos <= 1):
            raise ValueError("bad hit")
        out.append((sha, float(cos)))
    return out


def lookup(query):
    """ask() for the search path: None when vectors are off or anything at all goes wrong. Starts the process if gone."""
    if not os.path.exists(_path("vectors.json")):
        return None
    try:
        return ask(query) or None  # nothing embedded yet: keywords only
    except Exception as e:  # no file, dead port, a stranger on it, a killed process: all mean "start our own"
        if not isinstance(e, _Quiet):
            start()
        return None


def _fresh(path):
    try:
        return time.time() - os.path.getmtime(path) < STARTUP_GRACE
    except OSError:
        return False


def _boot():
    """Import the hook's own mememo by file, so an older copy in the interpreter wins nothing and no folder that
    holds numpy or onnxruntime is put in front of the interpreter's own."""
    return (
        "import sys, importlib.util as u; p = sys.argv[1]; "
        "s = u.spec_from_file_location('mememo', p + '/__init__.py', submodule_search_locations=[p]); "
        "m = u.module_from_spec(s); sys.modules['mememo'] = m; s.loader.exec_module(m); "
    )


def start():
    """Launch the background process detached and without waiting. The process itself refuses to run twice."""
    cfg = config()
    if not cfg or _fresh(_path("vectors.lock")):
        return False
    pkg = os.path.dirname(os.path.abspath(__file__))
    code = _boot() + "from mememo import vectors; vectors.main()"
    home = os.path.abspath(store.home())
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    # numpy's OpenBLAS reserves memory per core (646 MB here, 74 MB with one thread); one query needs no more
    kw["env"] = {**os.environ, "MEMEMO_HOME": home, "OPENBLAS_NUM_THREADS": "1"}
    kw["cwd"] = home  # not the project: Windows cannot delete or rename a folder a process sits in
    if os.name == "nt":
        flags = _NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)  # leave the agent's job object if it allows
        attempts = [flags | breakaway, flags]
    else:
        kw["start_new_session"] = True
        attempts = [0]
    for flags in attempts:
        try:
            subprocess.Popen([cfg["python"], "-I", "-c", code, pkg], creationflags=flags, **kw)
            return True
        except OSError as e:
            _log(f"start failed: {e}")
    return False


# ---- background process ----


def _claim(home_lock):
    for _ in range(2):
        try:
            os.close(os.open(home_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return True
        except FileExistsError:
            if _fresh(home_lock):
                return False
            try:
                os.remove(home_lock)
            except OSError:
                return False
    return False


def _claim_alone(lock):
    """Claim the startup lock, then look again: another process may have finished starting in between."""
    if alive() or not _claim(lock):
        return False
    if alive():
        _unlock(lock)
        return False
    return True


def alive(budget=1):
    try:
        _call({"q": ""}, budget)
        return True
    except Exception:
        return False


def _floats(blob):
    a = array("f")
    a.frombytes(blob)
    return a


def _matrix(blobs):
    try:
        import numpy as np
    except ImportError:  # CI and tests: plain lists, fine for a handful of vectors
        return [_floats(b) for b in blobs]
    return np.frombuffer(b"".join(blobs), dtype=np.float32).reshape(len(blobs), -1)


def _dots(mat, q):
    if isinstance(mat, list):
        return [sum(a * b for a, b in zip(row, q)) for row in mat]
    return (mat @ q).tolist()


def repair(con=None):
    """Recreate the embeddings table when it alone is unreadable (or has an old shape). It only caches what the
    notes say, so nothing is lost. A locked or busy database is not damage and raises."""
    own = con is None
    con = con or sqlite3.connect(index.db_path(), timeout=5)
    try:
        try:
            con.execute("select count(*), sum(length(v)), min(sha), min(model) from embeddings").fetchone()
        except sqlite3.OperationalError as e:
            if "no such table" in str(e):
                con.execute(TABLE)
                return False
            if "locked" in str(e) or "busy" in str(e):
                raise
        except sqlite3.DatabaseError:
            pass
        else:
            return False
        con.execute("drop table if exists embeddings")
        con.execute(TABLE)
        if not con.in_transaction:
            con.commit()
        return True
    finally:
        if own:
            con.close()


def _unlock(lock):
    try:
        os.remove(lock)
    except OSError:
        pass


class Server:
    def __init__(self, encode, version=__version__, idle=IDLE, poll=1.0, watch=False):
        """encode(text, query) -> normalized floats. Injectable so tests need no model. watch: leave once
        vectors.json is gone (`mememo vectors off`)."""
        import threading

        self.encode, self.version, self.idle, self.poll, self.watch = encode, version, idle, poll, watch
        self.lock, self.changed = threading.Lock(), threading.Event()
        self.model, self.slots = threading.Lock(), threading.BoundedSemaphore(MAX_CLIENTS)
        self.vecs, self.todo, self.sig, self.cache, self.reason = {}, 0, None, None, None
        self.size = None  # bytes per vector, from the model itself
        self.last_query = time.monotonic()

    def _encode(self, text, query):
        with self.model:  # one model call at a time: the session is not meant to be shared between threads
            return self.encode(text, query)

    def _sig(self):
        """What changes when the index does. A -wal that is missing or empty counts as absent: merely opening the
        database to read creates and removes it, which must not look like a change. A commit shows in the wal-index
        header (-shm) after the -wal bytes (and their stat) already changed, so that header is part of it."""
        path, out = index.db_path(), []
        for suffix in ("", "-wal"):
            try:
                st = os.stat(path + suffix)
                out.append((st.st_mtime_ns, st.st_size) if st.st_size or not suffix else None)
            except OSError:
                out.append(None)
        try:
            with open(path + "-shm", "rb") as f:
                out.append(f.read(48) if out[1] else None)
        except OSError:
            out.append(None)
        return out

    def _connect(self):
        con = sqlite3.connect(index.db_path(), timeout=5)
        con.execute(TABLE)
        return con

    def sync(self, batch=16):
        """Load stored vectors of live chunks, then embed the live chunks that have none. Superseded and deleted
        chunks drop out of memory here; the search side also re-checks them against the index."""
        self.size = self.size or 4 * len(self._encode("size", False))
        con = self._connect()
        try:
            live = [r[0] for r in con.execute("select sha from chunks where current=1 and superseded=0")]
            have = dict(
                con.execute(
                    "select v.sha, v.v from embeddings v join chunks c on c.sha=v.sha where v.model=? and c.current=1"
                    " and c.superseded=0",
                    (MODEL,),
                )
            )
            have = {s: v for s, v in have.items() if len(v) == self.size}  # one odd vector would fail every query
            todo = [s for s in live if s not in have]
            with self.lock:
                self.vecs, self.todo, self.cache = have, len(todo), None
            for i in range(0, len(todo), batch):
                if self.reason:
                    return
                rows = []
                for sha in todo[i : i + batch]:
                    claim, body = con.execute("select claim, body from chunks where sha=?", (sha,)).fetchone()
                    rows.append((sha, MODEL, array("f", self._encode(f"{claim}\n{body[:2500]}", False)).tobytes()))
                with con:
                    con.executemany("insert or replace into embeddings values(?,?,?)", rows)
                with self.lock:
                    self.vecs.update((r[0], r[2]) for r in rows)
                    self.todo -= len(rows)
                    self.cache = None
        finally:
            con.close()

    def _nap(self, seconds):
        end = time.monotonic() + seconds
        while not self.reason and time.monotonic() < end:
            time.sleep(min(0.2, self.poll))

    def _worker(self):
        fails, last = 0, None
        while not self.reason:
            if not self.changed.wait(self.poll):
                continue
            self.changed.clear()
            try:
                self.sync()
                fails, last = 0, None
            except Exception as e:  # a locked or damaged index: retry with a growing wait, say it once
                fails += 1
                said = f"{type(e).__name__}: {e}"
                if isinstance(e, sqlite3.DatabaseError):
                    try:
                        if repair(None):
                            fails -= 1
                    except Exception:
                        said += " (cannot repair in place; `mememo sweep --rebuild` replaces the index)"
                if said != last:
                    _log(f"sync failed: {said}")
                    last = said
                self._nap(min(self.poll * 2**fails, MAX_BACKOFF))
                self.changed.set()

    def rank(self, query):
        q = array("f", self._encode(query, True)).tolist()
        with self.lock:
            if self.cache is None:
                self.cache = (list(self.vecs), _matrix(list(self.vecs.values())) if self.vecs else [])
            shas, mat = self.cache
        scores = _dots(mat, q)
        best = sorted(range(len(scores)), key=lambda i: -scores[i])[:TOP]
        return [[shas[i], round(scores[i], 5)] for i in best]

    def _handle(self, conn, token):
        try:
            req = _unframe(token, _readline(conn, time.monotonic() + BUDGET, 1 << 16))
        except (_Quiet, ValueError, OSError):
            return  # not our client: no answer
        self.last_query = time.monotonic()
        reply = {"n": req.get("n")}
        if req.get("op") == "stop":
            self.reason = "stop"
        elif req.get("v") != self.version:
            reply["err"] = "version"
            self.reason = "version"
        else:
            reply["r"] = self.rank(str(req.get("q") or "")) if req.get("q") else []
            reply["have"], reply["todo"], reply["model"] = len(self.vecs), self.todo, MODEL
        try:
            conn.sendall(_frame(token, reply))
        except OSError:
            pass

    def _serve(self, conn, token):
        try:
            with conn:
                self._handle(conn, token)
        except Exception as e:  # one bad query must not end the process
            _log(f"query failed: {type(e).__name__}: {e}")
        finally:
            self.slots.release()

    def run(self, claimed=False):
        import secrets
        import socket
        import threading

        lock = _path("vectors.lock")
        os.makedirs(store.home(), exist_ok=True)
        if not claimed:
            if not _claim_alone(lock):
                return "running"
        if self.watch and not config():  # turned off while this process was starting
            _unlock(lock)
            return "off"
        srv = socket.create_server(("127.0.0.1", 0))
        srv.settimeout(self.poll)
        token = secrets.token_hex(16)
        info = {
            "port": srv.getsockname()[1],
            "token": token,
            "version": self.version,
            "model": MODEL,
            "pid": os.getpid(),
        }
        _write_private(_path("vectors.run"), json.dumps(info))
        _unlock(lock)
        worker = threading.Thread(target=self._worker, daemon=True)
        worker.start()
        self.changed.set()
        checked = time.monotonic()
        try:
            while not self.reason:
                if self.watch and not os.path.exists(_path("vectors.json")):
                    self.reason = "off"
                    break
                if time.monotonic() - checked >= self.poll:  # also while busy: queries must not hide index changes
                    checked, sig = time.monotonic(), self._sig()
                    if sig != self.sig:
                        self.sig = sig
                        self.changed.set()
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    if time.monotonic() - self.last_query > self.idle:
                        self.reason = "idle"
                    continue
                if self.slots.acquire(blocking=False):  # a thread per connection, so a silent one waits alone
                    threading.Thread(target=self._serve, args=(conn, token), daemon=True).start()
                else:
                    conn.close()
        finally:
            srv.close()
            worker.join(5)
            try:
                with open(_path("vectors.run"), encoding="utf-8") as f:
                    mine = json.load(f)["token"] == token
                if mine:
                    os.remove(_path("vectors.run"))
            except (OSError, ValueError, KeyError):
                pass
        return self.reason


def load_encoder(model_dir, threads=2):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.log_severity_level = 3
    opts.enable_cpu_mem_arena = False  # the arena keeps the memory of the longest note ever embedded
    sess = ort.InferenceSession(
        os.path.join(model_dir, "model_quantized.onnx"), opts, providers=["CPUExecutionProvider"]
    )
    names = {i.name for i in sess.get_inputs()}
    tok = Tokenizer.from_file(os.path.join(model_dir, "tokenizer.json"))
    tok.no_padding()
    tok.enable_truncation(512)

    def encode(text, query=False):
        e = tok.encode((QUERY_PREFIX if query else "") + text)
        given = (("input_ids", e.ids), ("attention_mask", e.attention_mask), ("token_type_ids", e.type_ids))
        v = sess.run(["sentence_embedding"], {k: np.array([x], dtype=np.int64) for k, x in given if k in names})[0][0]
        return v / np.linalg.norm(v)

    encode("warm up", True)
    return encode


def main():
    cfg = config()
    if not cfg or not _claim_alone(_path("vectors.lock")):
        return
    try:
        reason = Server(load_encoder(cfg["model"]), watch=True).run(claimed=True)
        _log(f"exit: {reason}")
    except BaseException as e:  # the lock stays, so the next attempt waits out the grace period
        _log(f"server failed: {type(e).__name__}: {e}")


# ---- mememo vectors on|off|status ----


def _sha256_ok(path, want):
    import hashlib

    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
    except OSError:
        return False
    return h.hexdigest() == want


def _get_model(dest, folder=None):
    """Put the pinned files into dest: copied from folder, or downloaded. Written under a temp name, verified, renamed."""
    import shutil
    import urllib.request

    os.makedirs(dest, exist_ok=True)
    for name, (want, remote) in FILES.items():
        target = os.path.join(dest, name)
        if _sha256_ok(target, want):
            continue
        tmp = f"{target}.{os.getpid()}.part"
        try:
            if folder:
                src = next(
                    (p for p in (os.path.join(folder, name), os.path.join(folder, remote)) if os.path.exists(p)), None
                )
                if not src:
                    raise SystemExit(f"mememo: {name} not found in {folder}")
                shutil.copyfile(src, tmp)
            else:
                print(f"downloading {name} ...", file=sys.stderr)
                with urllib.request.urlopen(REPO + remote, timeout=60) as r, open(tmp, "wb") as f:
                    shutil.copyfileobj(r, f)
            if not _sha256_ok(tmp, want):
                raise SystemExit(f"mememo: {name} does not match the pinned SHA-256; not installed")
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


def _has_packages(python):
    try:
        r = subprocess.run(
            [
                python,
                "-I",
                "-c",
                "import onnxruntime, numpy, tokenizers; assert tokenizers.Tokenizer.encode",
            ],  # 1.0rc: none
            capture_output=True,
            creationflags=_NO_WINDOW,
        )
        return r.returncode == 0
    except OSError:
        return False


def _find_python():
    """An interpreter that has the extra installed. The CLI may run on the bare base python (as the hooks do), so also
    look at the uv tool environment: next to the mememo script on POSIX, under `uv tool dir` on Windows."""
    exe = "python.exe" if os.name == "nt" else "python"
    sub = "Scripts" if os.name == "nt" else "bin"
    found = [sys.executable]
    script = store.which("mememo")
    if script:
        found.append(os.path.join(os.path.dirname(os.path.realpath(script)), exe))
    uv = store.which("uv")
    if uv:
        try:
            tools = subprocess.run([uv, "tool", "dir"], capture_output=True, text=True, creationflags=_NO_WINDOW).stdout
            found.append(os.path.join(tools.strip(), "mememo", sub, exe))
        except OSError:
            pass
    return next((p for p in found if p and os.path.exists(p) and _has_packages(p)), None)


def default_models():
    return os.environ.get("MEMEMO_MODELS") or os.path.join("~", ".cache", "mememo", "models")


def _abs(path):
    return os.path.abspath(os.path.expanduser(path))


def cmd(a):
    if a.action == "off":
        try:
            os.remove(_path("vectors.json"))  # first: the process also leaves by itself once this is gone
        except FileNotFoundError:
            pass
        except OSError as e:
            sys.exit(f"mememo: could not remove {_path('vectors.json')} ({e}); vectors are still on")
        try:
            _call({"op": "stop"}, 2)
        except Exception:
            pass  # not running, still loading, or slow: it sees the missing file and exits within seconds
        return print("vectors off (stored vectors stay in index.db; `vectors on` reuses them)")
    cfg = config()
    if a.action == "status":
        if not cfg:
            return print("vectors: off")
        print(f"vectors: on  python {cfg['python']}  model {cfg['model']}")
        try:
            r = _call({"q": ""}, 2)
            print(f"process: running, {r['have']} vectors, {r['todo']} chunks still to embed")
        except Exception as e:
            print(f"process: not running ({type(e).__name__}); the next prompt starts it")
        return
    if a.python:
        python = _abs(a.python)
        if not (os.path.exists(python) and _has_packages(python)):
            sys.exit(f"mememo: --python {python} cannot import onnxruntime, tokenizers and numpy")
    else:
        python = _find_python()
    if not python:
        sys.exit(f"mememo: onnxruntime, tokenizers and numpy are not importable. Install: {INSTALL}")
    model = os.path.join(_abs(a.models or default_models()), MODEL)
    _get_model(model, _abs(a.source) if a.source else None)
    _write_private(_path("vectors.json"), json.dumps({"python": python, "model": model}))
    print(f"vectors on: {MODEL}, run by {python}. Building in the background; see `mememo vectors status`.")
    start()
