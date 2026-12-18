import contextlib
import hashlib
import json
import math
import os
import re
import socket
import sys
import threading
import time
import zlib

import pytest

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

from mememo import index, search, store, vectors  # noqa: E402

SAME = {"ship": "release", "shipping": "release", "deploy": "release", "bug": "defect", "glitch": "defect"}
FILLER = set("how do we to the a by of is it what did".split())

vectors._matrix([bytes(4)])  # loads numpy now, as the real process does, not inside the first timed query


def embed(text, query=False):
    v = [0.0] * 64
    for w in re.findall("[a-z]+", text.lower()):
        w = SAME.get(w, w)
        if w not in FILLER:
            v[zlib.crc32(w.encode()) % 64] += 1
    n = math.sqrt(sum(x * x for x in v)) or 1
    return [x / n for x in v]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMEMO_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(vectors, "start", lambda: calls.append("start"))
    monkeypatch.setattr(
        vectors.ask, "__defaults__", (2,)
    )  # a loaded CI box must not turn the 250 ms budget into flakes
    calls.clear()
    yield tmp_path / "home"
    for s, t in started:  # a failed test must not leave its server thread running into the next tests
        s.reason = s.reason or "stop"
        t.join(5)
    started.clear()


started = []


calls = []


def note(topic, claim, lane="global", supersedes=None):
    store.add_card(lane, topic, "project", claim, "", supersedes)
    con = index.connect()
    index.sweep(con)
    return con


def prose(name, text):
    p = os.path.join(store.mem_root(), "global", f"{name}.md")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(f"---\ndescription: {name}\n---\n{text}\n")
    con = index.connect()
    index.sweep(con)
    return con


def turn_on():
    vectors._write_private(vectors._path("vectors.json"), json.dumps({"python": "py", "model": "m"}))


def ready(n, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        try:
            r = vectors._call({"q": ""}, 2)  # the 250 ms hook budget is not what is under test here
            if r["have"] == n and r["todo"] == 0:
                return
        except Exception:
            pass
        time.sleep(0.02)
    raise AssertionError("server did not finish embedding")


@contextlib.contextmanager
def server(**kw):
    s = vectors.Server(embed, poll=0.05, **kw)
    t = threading.Thread(target=s.run, daemon=True)
    t.start()
    end = time.time() + 5
    while not os.path.exists(vectors._path("vectors.run")) and time.time() < end:
        time.sleep(0.01)
    try:
        yield s
    finally:
        s.reason = s.reason or "stop"
        t.join(5)


def ids(hits):
    return [h["claim"] for h in hits]


SHIP = "We ship by tagging main."


def test_finds_a_note_asked_with_other_words():
    con = note("rel", SHIP)
    assert search.search(con, "how to release") == []
    turn_on()
    with server():
        ready(1)
        assert ids(search.search(con, "how to release")) == [SHIP]


def test_off_means_exactly_today(monkeypatch):
    con = note("rel", SHIP)
    monkeypatch.setattr(vectors, "ask", lambda q: pytest.fail("asked while off"))
    assert search.search(con, "how to release") == []
    assert ids(search.search(con, "tagging main")) == [SHIP]


def test_state_questions_keep_their_path_and_old_search_skips_vectors(monkeypatch):
    con = note("rocket", "Rocket is at version 3 and shipped.")
    monkeypatch.setattr(vectors, "lookup", lambda q: pytest.fail("asked"))
    want = ids(search.search(con, "what is the latest version of rocket", semantic=False))
    assert want and ids(search.search(con, "what is the latest version of rocket")) == want
    search.search(con, "how to release", include_old=True)
    search.search(con, "how to release", semantic=False)


def test_a_state_question_with_no_answer_of_its_own_may_use_meaning(monkeypatch):
    con = note("rel", SHIP)
    sha = sha_of(con, SHIP)
    q = "what is the current way we release"
    assert search.search(con, q) == []
    monkeypatch.setattr(vectors, "lookup", lambda _q: [(sha, 0.8)])
    assert ids(search.search(con, q)) == [SHIP]


def blend(con, monkeypatch, q, vec, lane=None):
    monkeypatch.setattr(vectors, "lookup", lambda _q: vec)
    return search.search(con, q, lane)


def give_vectors(con, *shas):
    con.execute("create table if not exists embeddings(sha text, model text, v blob, primary key(sha, model))")
    con.executemany("insert or replace into embeddings values(?,?,?)", [(s, vectors.MODEL, b"") for s in shas])
    con.commit()


def sha_of(con, claim):
    return con.execute("select sha from chunks where claim=?", (claim,)).fetchone()[0]


ZEBRA = "The zebra cache is flushed nightly by cron."
ACME = "Unrelated trivia about the acme rocket launch."


def test_keep_rule_cosine_or_most_of_the_words(monkeypatch):
    note("a", ZEBRA)
    con = note("b", ACME)
    a, b = sha_of(con, ZEBRA), sha_of(con, ACME)
    give_vectors(con, a, b)
    assert ids(blend(con, monkeypatch, "zebra cache cron nightly", [(b, 0.3)])) == [ZEBRA]  # all words, no vector
    assert ids(blend(con, monkeypatch, "something else entirely", [(b, 0.5), (a, 0.3)])) == [ACME]
    assert blend(con, monkeypatch, "something else entirely", [(b, 0.41)]) == []
    assert ids(blend(con, monkeypatch, "zebra cache jam", [(b, 0.1)])) == []  # 2 of 3 words is not enough


def test_score_is_cosine_plus_a_small_keyword_term(monkeypatch):
    note("a", "Alpha rocket gets tagged weekly.")
    con = note("b", "Beta rocket gets tagged weekly.")
    a, b = sha_of(con, "Alpha rocket gets tagged weekly."), sha_of(con, "Beta rocket gets tagged weekly.")
    assert ids(blend(con, monkeypatch, "alpha rocket tagged", [(a, 0.6), (b, 0.6)]))[0].startswith("Alpha")
    assert ids(blend(con, monkeypatch, "alpha rocket tagged", [(a, 0.5), (b, 0.7)]))[0].startswith("Beta")


def test_lane_boost_does_not_bury_a_much_better_match(monkeypatch):
    mine, other = "Zebra deploy goes through the blue pipeline.", "Zebra deploy runs from the green pipeline."
    note("a", mine, lane="dirs/mine")
    con = note("b", other, lane="dirs/other")
    a, b = sha_of(con, mine), sha_of(con, other)
    assert ids(blend(con, monkeypatch, "zebra deploy", [(a, 0.5), (b, 0.52)], "dirs/mine"))[0] == mine
    assert ids(blend(con, monkeypatch, "zebra deploy", [(a, 0.45), (b, 0.7)], "dirs/mine"))[0] == other


def test_at_most_two_chunks_per_file_and_k(monkeypatch):
    con = prose("many", "\n\n".join(f"Section {i} about rocket tagging number {i}. " * 40 for i in range(6)))
    shas = [r[0] for r in con.execute("select sha from chunks")]
    assert len(shas) > 2
    assert len(blend(con, monkeypatch, "rocket tagging", [(s, 0.8) for s in shas])) == 2


def test_superseded_and_deleted_never_come_back_through_vectors(monkeypatch):
    cid, _ = store.add_card("global", "rel", "project", SHIP, "")
    con = index.connect()
    index.sweep(con)
    old = sha_of(con, SHIP)
    assert ids(blend(con, monkeypatch, "how to release", [(old, 0.9)])) == [SHIP]
    note("rel2", "Releases now go through the pipeline.", supersedes=cid)
    assert old not in [h["id"] for h in blend(con, monkeypatch, "how to release", [(old, 0.9)])]
    con = prose("x", "Cows eat grass.")
    gone = con.execute("select sha from chunks where body like 'Cows%'").fetchone()[0]
    os.remove(os.path.join(store.mem_root(), "global", "x.md"))
    index.sweep(con)
    assert gone not in [h["id"] for h in blend(con, monkeypatch, "how to release", [(gone, 0.9)])]


def test_server_follows_the_index():
    con = note("rel", SHIP)
    turn_on()
    with server():
        ready(1)
        note("bug", "The login glitch came from an expired cookie.")
        ready(2)
        assert ids(search.search(con, "what was the login defect")) == ["The login glitch came from an expired cookie."]
        os.remove(os.path.join(store.mem_root(), "global", "bug.md"))
        index.sweep(con)
        ready(1)
        assert search.search(con, "what was the login defect") == []


def test_vectors_survive_a_restart_without_embedding_again():
    note("rel", SHIP)
    with server():
        ready(1)
    seen = []
    s = vectors.Server(lambda *a: seen.append(a) or embed(*a), poll=0.05)
    t = threading.Thread(target=s.run, daemon=True)
    t.start()
    time.sleep(0.3)
    ready(1)
    s.reason = "stop"
    t.join(5)
    assert [a for a in seen if not a[1]] == [("size", False)]


def raw(frame, token=None):
    info = json.load(open(vectors._path("vectors.run")))
    with socket.create_connection(("127.0.0.1", info["port"]), timeout=2) as s:
        s.sendall(frame if isinstance(frame, bytes) else vectors._frame(token or info["token"], frame))
        s.settimeout(1)
        try:
            return s.recv(65536)
        except OSError:
            return b""


def test_a_request_with_the_wrong_token_gets_no_answer():
    note("rel", SHIP)
    with server():
        ready(1)
        assert raw({"v": vectors.__version__, "n": "1", "q": "release"}, token="nope") == b""
        assert raw(b"hello\n") == b""
        assert raw(b'{"q":"x"}\n') == b""
        assert raw({"v": vectors.__version__, "n": "1", "q": "release"}) != b""


def test_a_silent_client_or_a_failing_query_does_not_end_the_process():
    note("rel", SHIP)
    with server() as s:
        ready(1)
        port = json.load(open(vectors._path("vectors.run")))["port"]
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            assert c.recv(1) == b""  # dropped after the short wait, not answered
        s.encode = lambda text, query: 1 / 0
        assert raw({"v": vectors.__version__, "n": "1", "q": "release"}) == b""
        s.encode = embed
        assert vectors.ask("release", budget=2) and s.reason is None


def test_run_file_is_private(home):
    note("rel", SHIP)
    with server():
        mode = os.stat(vectors._path("vectors.run")).st_mode & 0o777
        if os.name != "nt":
            assert mode == 0o600


def test_second_process_for_the_same_home_does_not_run():
    note("rel", SHIP)
    with server():
        assert vectors.Server(embed, poll=0.05).run() == "running"


def test_stale_lock_is_recovered_and_a_fresh_one_respected():
    lock = vectors._path("vectors.lock")
    os.makedirs(os.path.dirname(lock), exist_ok=True)
    open(lock, "w").close()
    assert vectors._claim(lock) is False
    old = time.time() - 3600
    os.utime(lock, (old, old))
    assert vectors._claim(lock) is True
    os.remove(lock)


def test_a_server_from_another_version_is_told_to_leave():
    note("rel", SHIP)
    s = vectors.Server(embed, version="0.0.1", poll=0.05)
    t = threading.Thread(target=s.run, daemon=True)
    t.start()
    time.sleep(0.2)
    turn_on()
    assert vectors.lookup("how to release") is None
    t.join(5)
    assert s.reason == "version" and not os.path.exists(vectors._path("vectors.run"))


def test_idle_server_exits_and_cleans_up():
    s = vectors.Server(embed, idle=0.2, poll=0.05)
    assert s.run() == "idle"
    assert not os.path.exists(vectors._path("vectors.run"))


def test_off_stops_the_process(capsys):
    note("rel", SHIP)
    turn_on()
    with server() as s:
        vectors.cmd(type("A", (), {"action": "off"}))
        time.sleep(0.2)
        assert s.reason == "stop"
    assert vectors.config() is None


class Stranger(threading.Thread):
    """Something that is not our server answering on the port from the run file."""

    def __init__(self, behave):
        super().__init__(daemon=True)
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.behave, self.token = behave, "t" * 32
        vectors._write_private(
            vectors._path("vectors.run"), json.dumps({"port": self.srv.getsockname()[1], "token": self.token})
        )
        self.start()

    def run(self):
        for _ in range(4):
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            with c:
                c.settimeout(2)
                try:
                    line = c.recv(65536)
                    self.behave(c, line, self.token)
                except OSError:
                    pass

    def close(self):
        self.srv.close()


def signed(obj):
    return lambda c, line, token: c.sendall(vectors._frame(token, obj(line)))


def reply(line, **kw):
    return {"n": json.loads(line.split(b" ", 1)[1])["n"], **kw}


BEHAVIOURS = {
    "garbage": lambda c, line, token: c.sendall(b"<html>hello</html>\n"),
    "silent": lambda c, line, token: time.sleep(1.5),
    "dies": lambda c, line, token: None,
    "wrong key": lambda c, line, token: c.sendall(vectors._frame("other", reply(line, r=[["a" * 64, 0.9]]))),
    "replayed": lambda c, line, token: c.sendall(vectors._frame(token, {"n": "old", "r": [["a" * 64, 0.9]]})),
    "bad shape": signed(lambda line: reply(line, r="oops")),
    "bad hit": signed(lambda line: reply(line, r=[["not a sha", 0.9]])),
    "bad score": signed(lambda line: reply(line, r=[["a" * 64, 7]])),
    "no result": signed(lambda line: reply(line)),
}


@pytest.mark.parametrize("name", BEHAVIOURS)
def test_a_bad_server_still_gets_keyword_results(name, monkeypatch):
    monkeypatch.setattr(vectors.ask, "__defaults__", (vectors.BUDGET,))
    con = note("rel", SHIP)
    turn_on()
    s = Stranger(BEHAVIOURS[name])
    try:
        t = time.perf_counter()
        assert ids(search.search(con, "tagging main")) == [SHIP]
        assert time.perf_counter() - t < vectors.BUDGET + 0.5
    finally:
        s.close()


def test_a_dead_port_or_missing_file_starts_the_process_and_still_answers():
    con = note("rel", SHIP)
    turn_on()
    assert ids(search.search(con, "tagging main")) == [SHIP]
    assert calls == ["start"]
    s = socket.create_server(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    vectors._write_private(vectors._path("vectors.run"), json.dumps({"port": port, "token": "x"}))
    assert ids(search.search(con, "tagging main")) == [SHIP]
    assert calls == ["start", "start"]


def test_a_slow_or_outdated_server_is_not_replaced(monkeypatch):
    monkeypatch.setattr(vectors.ask, "__defaults__", (vectors.BUDGET,))
    con = note("rel", SHIP)
    turn_on()
    s = Stranger(BEHAVIOURS["silent"])
    try:
        search.search(con, "tagging main")
    finally:
        s.close()
    assert calls == []


def test_start_command_and_lock_throttle(monkeypatch, home):
    monkeypatch.undo()
    monkeypatch.setenv("MEMEMO_HOME", str(home))
    started = []
    monkeypatch.setattr(vectors.subprocess, "Popen", lambda cmd, **kw: started.append((cmd, kw)))
    assert vectors.start() is False  # not turned on
    turn_on()
    assert vectors.start() is True
    cmd, kw = started[0]
    assert cmd[:3] == ["py", "-I", "-c"] and "vectors.main()" in cmd[3] and os.path.isdir(cmd[4])
    assert kw["cwd"] == str(home)  # never the project folder: Windows could not delete or rename it meanwhile
    assert kw["env"]["OPENBLAS_NUM_THREADS"] == "1"
    assert kw["env"]["MEMEMO_HOME"] == str(home) and kw["stdout"] == vectors.subprocess.DEVNULL
    if os.name == "nt":
        assert kw["creationflags"] & vectors._NO_WINDOW
    open(vectors._path("vectors.lock"), "w").close()
    assert vectors.start() is False and len(started) == 1


def test_hook_prompt_without_a_server_answers_from_keywords(home):
    note("rel", SHIP)
    turn_on()
    import subprocess

    hook = os.path.join(SRC, "mememo", "hook.py")
    payload = {"hook_event_name": "UserPromptSubmit", "prompt": "tagging main", "cwd": os.getcwd(), "session_id": "s"}
    r = subprocess.run(
        [sys.executable, "-I", "-S", hook],
        input=json.dumps(payload).encode(),
        capture_output=True,
        env={**os.environ, "MEMEMO_HOME": str(home)},
    )
    assert r.returncode == 0 and SHIP in json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]


# ---- installing the model ----


def fake_files(tmp_path, monkeypatch, layout="flat"):
    src = tmp_path / "src"
    table = {}
    for name, (_, remote) in vectors.FILES.items():
        data = name.encode() * 10
        p = src / (name if layout == "flat" else remote)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        table[name] = (hashlib.sha256(data).hexdigest(), remote)
    monkeypatch.setattr(vectors, "FILES", table)
    return src


@pytest.mark.parametrize("layout", ["flat", "hub"])
def test_model_is_copied_verified_and_reused(tmp_path, monkeypatch, layout):
    src = fake_files(tmp_path, monkeypatch, layout)
    dest = tmp_path / "models"
    vectors._get_model(str(dest), str(src))
    assert sorted(os.listdir(dest)) == sorted(vectors.FILES)
    stamp = os.stat(dest / "tokenizer.json").st_mtime_ns
    vectors._get_model(str(dest), str(tmp_path / "nowhere"))
    assert os.stat(dest / "tokenizer.json").st_mtime_ns == stamp


def test_a_file_with_the_wrong_hash_is_not_installed(tmp_path, monkeypatch):
    src = fake_files(tmp_path, monkeypatch)
    (src / "tokenizer.json").write_bytes(b"tampered")
    dest = tmp_path / "models"
    with pytest.raises(SystemExit, match="SHA-256"):
        vectors._get_model(str(dest), str(src))
    assert "tokenizer.json" not in os.listdir(dest) and not [n for n in os.listdir(dest) if n.endswith(".part")]


def test_pinned_download_is_https_and_hashes_are_sha256():
    assert vectors.REPO.startswith("https://") and re.search(r"/resolve/[0-9a-f]{40}/$", vectors.REPO)
    assert all(re.fullmatch(r"[0-9a-f]{64}", h) for h, _ in vectors.FILES.values())


def test_on_without_the_packages_says_how_to_install(monkeypatch):
    monkeypatch.setattr(vectors, "_find_python", lambda: None)
    a = type("A", (), {"action": "on", "python": None, "models": None, "source": None})
    with pytest.raises(SystemExit, match=r"git\+https://github.com/walangstudio/mememo"):
        vectors.cmd(a)
    assert vectors.config() is None


def test_on_records_the_interpreter_and_status_reports(tmp_path, monkeypatch, capsys):
    src = fake_files(tmp_path, monkeypatch)
    monkeypatch.setattr(vectors, "_find_python", lambda: "/venv/python")
    a = type("A", (), {"action": "on", "python": None, "models": str(tmp_path / "m"), "source": str(src)})
    vectors.cmd(a)
    cfg = vectors.config()
    assert cfg["python"] == "/venv/python" and cfg["model"].startswith(str(tmp_path / "m"))
    assert calls == ["start"]
    vectors.cmd(type("A", (), {"action": "status"}))
    assert "not running" in capsys.readouterr().out
    vectors.cmd(type("A", (), {"action": "off"}))
    vectors.cmd(type("A", (), {"action": "status"}))
    assert capsys.readouterr().out.strip().endswith("vectors: off")


def test_no_text_suggests_installing_plain_mememo_from_pypi():
    assert vectors.INSTALL == 'uv tool install --force "mememo[vectors] @ git+https://github.com/walangstudio/mememo"'
    for name in os.listdir(os.path.join(SRC, "mememo")):
        if name.endswith(".py"):
            text = open(os.path.join(SRC, "mememo", name), encoding="utf-8").read()
            assert not re.search(r"(?:install|add)\s+['\"]?mememo", text), name


def counting(s):
    n = []
    real = s.sync
    s.sync = lambda *a, **k: n.append(1) or real(*a, **k)
    return n


def run_server(s):
    t = threading.Thread(target=s.run, daemon=True)
    t.start()
    started.append((s, t))
    return t


def quiet(n, secs=0.3):
    """len(n) once it has not grown for secs: a loaded box delays the settling sync, it must not be miscounted."""
    last, since, end = len(n), time.monotonic(), time.monotonic() + 30
    while time.monotonic() < end:
        time.sleep(0.02)
        if len(n) != last:
            last, since = len(n), time.monotonic()
        elif time.monotonic() - since >= secs:
            break
    return last


def test_the_worker_syncs_on_change_only_and_settles_after_its_own_writes():
    note("rel", SHIP)
    s = vectors.Server(embed, poll=0.02)
    n = counting(s)
    t = run_server(s)
    ready(1)
    settled = quiet(n)
    time.sleep(0.6)
    assert len(n) == settled and settled <= 3
    note("bug", "The login glitch came from an expired cookie.")
    ready(2)
    time.sleep(0.3)
    assert len(n) > settled
    s.reason = "stop"
    t.join(5)


def test_a_failed_sync_is_retried():
    note("rel", SHIP)
    s = vectors.Server(embed, poll=0.02)
    real, fails = s.sync, []

    def flaky(*a, **k):
        if not fails:
            fails.append(1)
            raise OSError("locked")
        return real(*a, **k)

    s.sync = flaky
    t = run_server(s)
    ready(1)
    s.reason = "stop"
    t.join(5)
    assert fails


def test_the_process_imports_the_hooks_own_mememo_and_adds_nothing_to_the_path(tmp_path):
    import subprocess

    old = tmp_path / "old" / "mememo"
    old.mkdir(parents=True)
    (old / "__init__.py").write_text("__version__ = '0.0.1'\n")
    pkg = os.path.join(SRC, "mememo")
    code = (
        f"import sys; sys.path.insert(0, {str(old.parent)!r}); n = len(sys.path); "
        + vectors._boot()
        + "from mememo import vectors; print(vectors.__file__, vectors.__version__, len(sys.path) == n)"
    )
    r = subprocess.run([sys.executable, "-I", "-c", code, pkg], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    file, version, same = r.stdout.split()
    assert os.path.samefile(file, os.path.join(pkg, "vectors.py")) and version == vectors.__version__
    assert same == "True"


def test_rebuilding_the_index_keeps_vectors_and_works_with_the_database_open():
    con = note("rel", SHIP)
    give_vectors(con, sha_of(con, SHIP))
    other = index.connect()  # the background process holds it open for a moment; Windows cannot delete then
    assert index.reindex() == 1
    assert os.path.exists(index.db_path())
    assert con.execute("select count(*) from embeddings").fetchone()[0] == 1
    assert [r[0] for r in other.execute("select claim from chunks where current=1")] == [SHIP]
    assert con.execute("select count(*) from fts where fts match 'tagging'").fetchone()[0] == 1
    other.close()


def test_relative_paths_are_made_absolute(tmp_path, monkeypatch):
    src = fake_files(tmp_path, monkeypatch)
    py = tmp_path / "venv" / "python"
    py.parent.mkdir()
    py.write_text("")
    monkeypatch.setattr(vectors, "_has_packages", lambda p: True)
    monkeypatch.chdir(tmp_path)
    a = type("A", (), {"action": "on", "python": "venv/python", "models": "m", "source": "src"})
    vectors.cmd(a)
    cfg = vectors.config()
    assert cfg["python"] == str(py) and os.path.isabs(cfg["model"]) and cfg["model"].startswith(str(tmp_path))
    assert src.exists()


def test_a_relative_home_is_passed_on_as_an_absolute_one(tmp_path, monkeypatch):
    monkeypatch.undo()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MEMEMO_HOME", "rel-home")
    started = []
    monkeypatch.setattr(vectors.subprocess, "Popen", lambda cmd, **kw: started.append(kw))
    turn_on()
    assert vectors.start()
    assert started[0]["env"]["MEMEMO_HOME"] == str(tmp_path / "rel-home") == started[0]["cwd"]


def test_an_explicit_python_that_does_not_work_is_an_error_not_a_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(vectors, "_find_python", lambda: pytest.fail("fell back"))
    monkeypatch.setattr(vectors, "_has_packages", lambda p: False)
    a = type("A", (), {"action": "on", "python": str(tmp_path / "nope"), "models": None, "source": None})
    with pytest.raises(SystemExit, match="--python"):
        vectors.cmd(a)
    assert vectors.config() is None


def test_a_note_without_a_vector_passes_the_keyword_rule_not_the_80_percent_rule(monkeypatch):
    new = "Zebra gateway deploys use the blue pipeline."
    other = "Totally different note about acme."
    note("a", new)
    con = note("b", other)
    give_vectors(con, sha_of(con, other))
    # 3 of 5 query words: today's rule keeps it; the 80% rule would not
    got = blend(con, monkeypatch, "zebra gateway deploys quickly yesterday", [(sha_of(con, other), 0.1)])
    assert ids(got) == [new]


def test_a_note_without_a_vector_competes_fairly(monkeypatch):
    new, old = "Zebra gateway deploys use the blue pipeline.", "Zebra gateway deploys happen on fridays."
    note("a", new)
    con = note("b", old)
    give_vectors(con, sha_of(con, old))
    q = "zebra gateway deploys"
    weak = blend(con, monkeypatch, q, [(sha_of(con, old), 0.38)])
    assert ids(weak)[0] == new  # an unembedded note that passes the keyword rule beats a weak vector hit
    decent = blend(con, monkeypatch, q, [(sha_of(con, old), 0.6)])
    assert ids(decent)[0] == old
    strong = blend(con, monkeypatch, q, [(sha_of(con, old), 0.9)])
    assert ids(strong)[0] == old


def test_the_process_leaves_when_vectors_are_turned_off_even_while_loading_or_unreachable():
    note("rel", SHIP)
    turn_on()
    s = vectors.Server(embed, poll=0.05, watch=True)
    t = run_server(s)
    ready(1)
    os.remove(vectors._path("vectors.json"))
    t.join(5)
    assert s.reason == "off" and not t.is_alive()
    os.makedirs(vectors._path("."), exist_ok=True)
    assert vectors.Server(embed, poll=0.05, watch=True).run() == "off"  # gone before it even started serving
    assert not os.path.exists(vectors._path("vectors.lock"))


def test_off_reports_a_config_it_could_not_remove(monkeypatch):
    turn_on()
    real = os.remove

    def deny(p):
        if str(p).endswith("vectors.json"):
            raise PermissionError("in use")
        return real(p)

    monkeypatch.setattr(os, "remove", deny)
    with pytest.raises(SystemExit, match="vectors.json"):
        vectors.cmd(type("A", (), {"action": "off"}))


def test_off_survives_the_process_removing_its_own_run_file(monkeypatch):
    turn_on()
    vectors._write_private(vectors._path("vectors.run"), "{}")
    real = os.remove

    def deny(p):
        if str(p).endswith("vectors.run"):
            raise PermissionError("in use")
        return real(p)

    monkeypatch.setattr(os, "remove", deny)
    vectors.cmd(type("A", (), {"action": "off"}))
    assert vectors.config() is None


@pytest.mark.parametrize("keep", [0, 8192])
def test_rebuild_repairs_a_damaged_index(keep):
    note("rel", SHIP).close()
    with open(index.db_path(), "rb") as f:
        good = f.read(keep)
    for suffix in ("-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            os.remove(index.db_path() + suffix)
    with open(index.db_path(), "wb") as f:
        f.write(good + b"not a database " * 4000)
    assert index.reindex() == 1
    assert ids(search.search(index.connect(), "ship tagging main")) == [SHIP]


def test_a_bare_state_question_does_not_pull_in_another_projects_note(monkeypatch):
    mine, theirs, shared = "dirs/mine", "dirs/theirs", "global"
    note("other", "Other project status: the build is green.", lane=theirs)
    note("rules", "Global status page lives on the wiki.", lane=shared)
    con = note("here", "This project status: the parser is half done.", lane=mine)
    other, glob, here = (
        sha_of(con, c)
        for c in (
            "Other project status: the build is green.",
            "Global status page lives on the wiki.",
            "This project status: the parser is half done.",
        )
    )
    con.execute("delete from chunks where sha=?", (here,))  # this project has no notes
    con.commit()
    q = "what is the status?"
    assert ids(blend(con, monkeypatch, q, [(other, 0.3)], mine)) == []  # not even the 80% rule with "status"
    assert ids(blend(con, monkeypatch, q, [(other, 0.8)], mine)) == []  # another lane's note is not this project's
    assert ids(blend(con, monkeypatch, q, [(glob, 0.8)], mine)) == ["Global status page lives on the wiki."]
    assert ids(blend(con, monkeypatch, q, [(glob, 0.3)], mine)) == []


def test_a_state_question_with_a_subject_still_finds_it_by_words(monkeypatch):
    con = note("zeb", "Zebra status: the cache is rebuilt nightly.", lane="dirs/theirs")
    assert ids(
        blend(
            con,
            monkeypatch,
            "what is the status of zebra?",
            [(sha_of(con, "Zebra status: the cache is rebuilt nightly."), 0.1)],
            "dirs/mine",
        )
    ) == ["Zebra status: the cache is rebuilt nightly."]


def test_a_persistent_error_backs_off_and_is_logged_once():
    note("rel", SHIP)
    s = vectors.Server(embed, poll=0.02)
    n = []

    def broken(*a, **k):
        n.append(time.monotonic())
        raise OSError("disk image is broken")

    s.sync = broken
    t = run_server(s)
    time.sleep(1.0)
    s.reason = "stop"
    t.join(5)
    assert len(n) <= 7, len(n)
    assert open(vectors._path("vectors.log")).read().count("disk image is broken") == 1


def test_a_damaged_embeddings_table_alone_is_recreated_by_the_process_and_by_rebuild():
    con = note("rel", SHIP)
    con.execute("create table embeddings(oops)")  # an old or damaged shape; chunks are fine
    con.commit()
    s = vectors.Server(embed, poll=0.02)
    t = run_server(s)
    ready(1)
    s.reason = "stop"
    t.join(5)
    con.execute("drop table embeddings")
    con.execute("create table embeddings(oops)")
    con.commit()
    index.reindex()
    assert con.execute("select count(*) from chunks where current=1").fetchone()[0] == 1
    assert [r[1] for r in con.execute("pragma table_info(embeddings)")] == ["sha", "model", "v"]


def planted(tmp_path, monkeypatch):
    bad = tmp_path / "work"
    bad.mkdir()
    exe = ".exe" if os.name == "nt" else ""
    for name in ("mememo", "uv", "python"):
        (bad / (name + exe)).write_text("")
        os.chmod(bad / (name + exe), 0o755)
    (bad / "sub").mkdir()
    (bad / "sub" / ("python" + exe)).write_text("")
    monkeypatch.chdir(bad)
    return bad


def test_python_is_never_taken_from_the_current_folder(tmp_path, monkeypatch):
    bad = planted(tmp_path, monkeypatch)
    safe = tmp_path / "bin"
    safe.mkdir()
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", str(bad), str(bad / "sub"), str(safe)]))
    tried = []
    monkeypatch.setattr(vectors, "_has_packages", lambda p: tried.append(p) or False)
    ran = []
    monkeypatch.setattr(vectors.subprocess, "run", lambda cmd, **kw: ran.append(cmd) or type("R", (), {"stdout": ""})())
    monkeypatch.setattr(sys, "executable", str(tmp_path / "real-python"))
    assert vectors._find_python() is None
    assert not [p for p in tried + [c[0] for c in ran] if str(bad) in str(p)], (tried, ran)


def test_a_mememo_script_on_the_real_path_still_leads_to_its_python(tmp_path, monkeypatch):
    planted(tmp_path, monkeypatch)
    env = tmp_path / "env"
    env.mkdir()
    exe = ".exe" if os.name == "nt" else ""
    for name in ("mememo", "python"):
        (env / (name + exe)).write_text("")
        os.chmod(env / (name + exe), 0o755)
    monkeypatch.setenv("PATH", str(env))
    monkeypatch.setattr(vectors, "_has_packages", lambda p: os.path.dirname(p) == str(env))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "real-python"))
    assert os.path.samefile(vectors._find_python(), env / ("python" + exe))


def hold(n, port):
    return [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(n)]


def fast_asks(n=5):
    fast = 0
    for _ in range(n):
        t = time.perf_counter()
        try:
            assert vectors.ask("release")
        except vectors._Quiet:  # stalled past the budget on a loaded box: counts as slow, not as broken
            continue
        fast += time.perf_counter() - t < 1
    return fast


def test_idle_connections_do_not_delay_a_query():
    note("rel", SHIP)
    turn_on()
    with server():
        ready(1)
        port = json.load(open(vectors._path("vectors.run")))["port"]
        idle = hold(20, port)
        try:
            # served one by one, 20 silent clients cost 20 x BUDGET = 5 s and only the last asks come back fast;
            # one slow ask in 5 rides out a load stall
            assert fast_asks() >= 4
        finally:
            for c in idle:
                c.close()


def test_the_model_is_never_called_by_two_threads_at_once():
    note("rel", SHIP)
    note("bug", "The login glitch came from an expired cookie.")
    inside, worst = [0], [0]

    def slow(text, query=False):
        inside[0] += 1
        worst[0] = max(worst[0], inside[0])
        time.sleep(0.02)
        inside[0] -= 1
        return embed(text, query)

    s = vectors.Server(slow, poll=0.02)
    t = run_server(s)
    turn_on()
    ready(2)
    threads = [threading.Thread(target=lambda: vectors.ask("release", budget=3)) for _ in range(6)]
    [x.start() for x in threads]
    [x.join() for x in threads]
    s.reason = "stop"
    t.join(5)
    assert worst[0] == 1


def test_rebuild_replaces_an_index_whose_embeddings_pages_are_really_corrupt():
    con = note("rel", SHIP)
    con.execute("pragma journal_mode=delete")
    con.execute(vectors.TABLE)
    con.executemany("insert into embeddings values(?,?,?)", [(f"{i:064x}", "m", os.urandom(3000)) for i in range(400)])
    con.commit()
    con.close()
    data = bytearray(open(index.db_path(), "rb").read())
    for off in range(len(data) // 2, len(data) // 2 + 3 * 4096):
        data[off] = 0xFF
    open(index.db_path(), "wb").write(bytes(data))
    assert index.reindex() == 1
    con = index.connect()
    assert con.execute("select count(*) from chunks where current=1").fetchone()[0] == 1


def test_stored_vectors_of_another_size_are_embedded_again():
    con = note("rel", SHIP)
    note("db", "The database is postgres.")
    turn_on()
    with server():
        ready(2)
    sha = con.execute("select sha from chunks where claim=?", (SHIP,)).fetchone()[0]
    con.execute("update embeddings set v=? where sha=?", (b"\0" * 3072, sha))
    con.commit()
    with server():
        ready(2)
        assert ids(search.search(con, "how to release")) == [SHIP]
    assert con.execute("select distinct length(v) from embeddings").fetchall()[0][0] == 256


def test_the_worker_has_ended_when_the_server_returns():
    note("rel", SHIP)
    before = set(threading.enumerate())
    with server():
        ready(1)
    assert not [t for t in threading.enumerate() if t not in before and "_worker" in t.name]


def test_a_second_process_that_claims_the_lock_late_leaves(monkeypatch):
    note("rel", SHIP)
    with server():
        ready(1)
        first = json.load(open(vectors._path("vectors.run")))["token"]
        answers = iter([False])  # it looked before the first one was ready
        monkeypatch.setattr(vectors, "alive", lambda *a: next(answers, True))
        late = vectors.Server(embed, poll=0.05, idle=0.2)
        assert late.run() == "running"
        assert json.load(open(vectors._path("vectors.run")))["token"] == first
        assert not os.path.exists(vectors._path("vectors.lock"))
