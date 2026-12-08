"""Behaviours that no other test would miss: each test here fails when the one line it names is removed."""

import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import types

import pytest

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

from mememo import binding, capture, hook, index, live, search, store, vectors  # noqa: E402

LANE = "repos/acme/rocket"
RULE = "Run clippy before every push"
ASK = "should clippy run before a push"
started = []


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMEMO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.delenv(capture.GUARD, raising=False)
    monkeypatch.setattr(capture, "spawn", lambda: None)
    monkeypatch.setattr(vectors, "start", lambda: started.append(1))  # no test here starts a real process
    started.clear()
    return tmp_path / "home"


def rule():
    store.add_card("global", "ci", "feedback", RULE, "the user said so")
    index.sweep()


def run_main(monkeypatch, payload):
    """hook.main() as the agent calls it, without a process: what it writes to stdout."""
    out = io.BytesIO()
    with monkeypatch.context() as m:
        m.setattr(sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(json.dumps(payload).encode())))
        m.setattr(sys, "stdout", types.SimpleNamespace(buffer=out))
        hook.main()
    return out.getvalue().decode()


def hook_log():
    with open(os.path.join(store.home(), "hook.log"), encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def rocket(tmp_path, monkeypatch):
    """A known checkout of acme/rocket that needs no git: each test replaces what would run it."""
    clone = tmp_path / "work" / "rocket"
    (clone / ".git").mkdir(parents=True)
    (clone / ".git" / "config").write_text('[remote "origin"]\n\turl = https://git.example/acme/rocket.git\n')
    live._write(os.path.join(live._dir(), "repos.json"), {LANE: str(clone)})
    return clone


def test_the_daily_cap_stops_a_run_before_it_calls_the_model():
    capture.set_mode("review")
    capture.record_prompt({"session_id": "s", "cwd": os.getcwd(), "prompt": "The zebra service listens on port 6543"})
    capture.on_stop({"session_id": "s", "last_assistant_message": "noted"})
    con = capture._db()
    con.execute("insert into calls values(?,?)", (time.strftime("%Y-%m-%d"), capture.DAILY_CALLS))
    calls = []
    assert capture.run(lambda *a: calls.append(a) or {"items": []}, force=True) == "ok"
    assert not calls and capture._calls_today(con) == capture.DAILY_CALLS
    assert [r[0] for r in con.execute("select status from turns")] == ["new"]  # it waits for tomorrow


def test_notes_still_arrive_when_the_live_check_raises(tmp_path, monkeypatch):
    rule()

    def boom(*a):
        raise RuntimeError("live check broke")

    monkeypatch.setattr(live, "wanted", boom)
    text, hits = hook._prompt({"cwd": str(tmp_path), "prompt": ASK})
    assert hits == 1 and RULE in text and "<live-git" not in text
    assert "ERROR live RuntimeError: live check broke" in hook_log()


def test_a_remote_that_does_not_answer_in_time_is_killed_and_called_unreachable(rocket, monkeypatch):
    calls = []

    class Hung:
        returncode = None

        def __init__(self, cmd, **kw):
            self.cmd = cmd

        def wait(self, timeout=None):
            calls.append((self.cmd, timeout))
            raise subprocess.TimeoutExpired(self.cmd, timeout)

        def kill(self):
            calls.append((self.cmd, "killed"))

    monkeypatch.setattr(store, "which", lambda name: name)
    monkeypatch.setattr(subprocess, "Popen", Hung)
    text = live.block(LANE)
    assert "could not be reached" in text and "never checked" in text
    remote = [how for cmd, how in calls if "ls-remote" in cmd]
    assert remote == [live.TIMEOUT, "killed"]


def test_a_failed_remote_is_not_asked_again_for_two_minutes(rocket, monkeypatch):
    asked = []
    monkeypatch.setattr(live, "_local", lambda path: {})
    monkeypatch.setattr(live, "_remote", lambda path: asked.append(path))
    for _ in range(3):  # never reached before: nothing is fresh, only the failure is remembered
        assert "could not be reached" in live.block(LANE)
    assert len(asked) == 1
    seen = live._read(live._cache(LANE))
    seen["failed"] -= live.MAX_AGE + 1
    live._write(live._cache(LANE), seen)
    live.block(LANE)
    assert len(asked) == 2


def test_a_check_is_reused_until_the_local_branches_change(rocket, monkeypatch):
    asked, local = [], {"refs/heads/main": "a" * 40}
    refs = {"default": "main", "refs/heads/main": "a" * 40}
    monkeypatch.setattr(live, "_local", lambda path: dict(local))
    monkeypatch.setattr(live, "_git", lambda *a, **kw: None)  # the dates of the commits: not read here
    monkeypatch.setattr(live, "_remote", lambda path: asked.append(path) or refs)
    first = live.block(LANE)
    assert "Read live from the remote" in first and live.block(LANE) == first and len(asked) == 1
    local["refs/heads/main"] = "b" * 40  # a commit, push or fetch since the check
    assert "local branch differs" in live.block(LANE)
    assert len(asked) == 2


def test_unchanged_prose_does_not_take_the_newer_date_of_the_note_above_it():
    path = os.path.join(store.mem_root(), "global", "zebra.md")
    os.makedirs(os.path.dirname(path))
    below = "## Host\nThe zebra host is acme-1.\n"

    def write(above):
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"---\ndescription: zebra\n---\n## Port\n{above}\n\n{below}")
        con = index.connect()
        index.sweep(con)
        return con.execute("select date from chunks where current=1 and body like '%acme-1%'").fetchall()

    assert write("2024-01-05 The zebra port is 5433.") == [("2024-01-05",)]
    assert write("2024-03-01 The zebra port moved to 6543 on this day.") == [("2024-01-05",)]


def test_a_sweep_waits_for_the_one_before_it_instead_of_failing():
    rule()
    first = sqlite3.connect(index.db_path(), isolation_level=None)
    first.execute("begin immediate")  # another session's sweep, in the middle of its work
    first.execute("update chunks set last_seen=last_seen+1")
    store.add_card("global", "ci", "feedback", "Run the formatter before every commit", "the user said so")
    going, result = threading.Event(), []

    def second():
        going.set()
        try:
            result.append(index.sweep())
        except Exception as e:
            result.append(e)

    t = threading.Thread(target=second, daemon=True)
    t.start()
    going.wait(5)
    time.sleep(0.3)
    assert not result  # still waiting
    first.execute("commit")
    t.join(10)
    first.close()
    assert result == [1]
    con = index.connect()
    assert con.execute("select count(*) from chunks where current=1 and claim like '%formatter%'").fetchone()[0] == 1


def test_a_reply_to_another_question_is_refused():
    srv = socket.create_server(("127.0.0.1", 0))
    token, hit = "t" * 32, ["a" * 64, 0.9]
    vectors._write_private(vectors._path("vectors.run"), json.dumps({"port": srv.getsockname()[1], "token": token}))

    def answer(nonce):
        conn, _ = srv.accept()
        with conn:
            asked = vectors._unframe(token, conn.recv(65536))
            conn.sendall(vectors._frame(token, {"n": nonce or asked["n"], "r": [hit]}))

    try:
        for nonce, stale in ((None, False), ("0" * 16, True)):
            t = threading.Thread(target=answer, args=(nonce,), daemon=True)
            t.start()
            if stale:  # signed with the right token, but an answer to some earlier question
                with pytest.raises(ValueError, match="stale"):
                    vectors.ask("how do we ship", 2)
            else:
                assert vectors.ask("how do we ship", 2) == [tuple(hit)]
            t.join(5)
    finally:
        srv.close()


def test_session_start_starts_the_vector_process_only_when_on_and_not_running(tmp_path, monkeypatch):
    ask = {"cwd": str(tmp_path), "session_id": "s", "source": "startup"}
    hook._session_start(ask)
    assert not started  # vectors are off
    vectors._write_private(vectors._path("vectors.json"), json.dumps({"python": "py", "model": "m"}))
    hook._session_start(ask)
    assert started == [1]
    monkeypatch.setattr(vectors, "alive", lambda budget=1: True)
    hook._session_start(ask)
    assert started == [1]


def test_a_slash_command_gets_no_recall(tmp_path, monkeypatch):
    rule()
    monkeypatch.setattr(binding, "yields", lambda data, default: False)
    ask = {"hook_event_name": "UserPromptSubmit", "cwd": str(tmp_path), "prompt": ASK}
    assert RULE in run_main(monkeypatch, ask)
    assert run_main(monkeypatch, {**ask, "prompt": "/" + ASK}) == ""
    assert run_main(monkeypatch, {**ask, "prompt": "  /" + ASK}) == ""


def test_an_error_in_the_binding_check_silences_a_prompt_that_would_have_been_answered(tmp_path, monkeypatch):
    rule()
    ask = {"hook_event_name": "UserPromptSubmit", "cwd": str(tmp_path), "prompt": ASK}
    monkeypatch.setattr(binding, "yields", lambda data, default: False)
    assert RULE in run_main(monkeypatch, ask)  # control: this prompt does recall the note

    def boom(data, default):
        raise OSError("settings unreadable")

    monkeypatch.setattr(binding, "yields", boom)
    assert run_main(monkeypatch, ask) == ""
    assert "ERROR binding OSError: settings unreadable" in hook_log()


def facts(*said):
    """Queue one proposal per message, each a fact in the user's own words, with nothing to replace."""
    for i, text in enumerate(said):
        capture.record_prompt({"session_id": f"s{i}", "cwd": os.getcwd(), "prompt": text})
        capture.on_stop({"session_id": f"s{i}", "last_assistant_message": "noted"})

    def model(name, prompt, schema):
        batch = json.loads(prompt[prompt.index("[{") :])
        return {"items": [{"n": x["n"], "kind": "new_fact", "claim": x["user"], "quote": x["user"]} for x in batch]}

    assert capture.run(model) == "ok"
    con = capture._db()
    return con, [r[0] for r in con.execute("select id from items where status='waiting' order by id")]


def test_no_model_call_is_started_once_capture_is_off():
    con = capture._db()
    capture.set_mode("off")  # turned off between two calls of a running job
    calls = []
    with pytest.raises(capture.Off):
        capture._ask(con, lambda *a: calls.append(a) or {"items": []}, "haiku", "p", {})
    assert not calls and capture._calls_today(con) == 0


def test_auto_stops_saving_the_moment_capture_is_turned_off(monkeypatch):
    capture.set_mode("review")
    con, ids = facts("Zebra listens on port 6543", "Rocket listens on port 7000")
    assert len(ids) == 2
    capture.set_mode("auto")
    real = capture.apply

    def apply_then_off(con, iid, replaces=None):
        try:
            return real(con, iid, replaces)
        finally:
            capture.set_mode("off")

    monkeypatch.setattr(capture, "apply", apply_then_off)
    capture._auto_round(con, ids)
    assert [r[0] for r in con.execute("select status from items order by id")] == ["applied", "waiting"]


def test_a_job_that_finds_capture_off_deletes_the_messages_at_once():
    capture.set_mode("review")
    capture.record_prompt({"session_id": "s", "cwd": os.getcwd(), "prompt": "The zebra service listens on port 6543"})
    capture.on_stop({"session_id": "s", "last_assistant_message": "noted"})

    def model(name, prompt, schema):
        capture.set_mode("off")  # not `capture off`, which purges itself: only the job is left to do it
        return {"items": []}

    assert capture.run(model) == "ok"
    assert capture._db().execute("select count(*) from turns").fetchone()[0] == 0


def test_a_note_with_too_much_unread_text_is_not_replaced():
    def answer(lines):
        note = "\n".join(
            ["The zebra runbook", *(f"step {i:04d} of the zebra runbook, as written" for i in range(lines))]
        )
        return capture.verify({"op": "supersede", "targets": ["m-old"], "keep": []}, ["m-old"], {"m-old": note})

    op, targets, keep = answer(150)
    assert (op, targets) == ("supersede", ["m-old"]) and keep[-1].startswith("step 0149")  # the unread end goes along
    assert sum(map(len, keep)) < capture.MAX_UNSEEN
    assert answer(400) == ("unsure", [], [])


def test_the_newest_of_more_than_a_thousand_cards_about_one_subject_is_not_cut_off():
    path = os.path.join(store.mem_root(), "repos", "o", "foo", "builds.md")
    os.makedirs(os.path.dirname(path))
    day = time.strftime("%Y-%m-%d")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("---\nname: builds\ndescription: zebra builds\nmetadata:\n  type: project\n---\n")
        f.write("".join(f"\n## zebra build {i} is out\nid: {store.new_id()} | date: {day}\n" for i in range(1005)))
    con = index.connect()
    index.sweep(con)
    hits = search.search(con, "what is the latest zebra build?", "repos/o/foo")
    assert hits[0]["claim"] == "zebra build 1004 is out"


def test_a_stop_hook_that_cannot_sweep_still_records_the_reply(tmp_path, monkeypatch):
    capture.set_mode("review")
    ask = {"session_id": "s", "cwd": str(tmp_path)}
    capture.record_prompt({**ask, "prompt": "The zebra service listens on port 6543"})

    def busy():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(index, "sweep", busy)
    monkeypatch.setattr(binding, "yields", lambda data, default: False)
    assert run_main(monkeypatch, {**ask, "hook_event_name": "Stop", "last_assistant_message": "noted"}) == ""
    assert [r[0] for r in capture._db().execute("select reply from turns")] == ["noted"]
    assert "ERROR sweep database is locked" in hook_log()


def test_a_lock_taken_over_as_stale_does_not_fail_the_write_that_was_done(monkeypatch):
    real = os.remove

    def taken(path):
        real(path)
        if str(path).endswith(".lock"):  # as if another writer had removed it first
            raise FileNotFoundError(path)

    monkeypatch.setattr(os, "remove", taken)
    cid, path = store.add_card("global", "ci", "feedback", RULE, "the user said so")
    other, _ = store.add_card("global", "ci", "feedback", "Run the formatter before every commit", "")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    assert cid in text and other in text and not os.path.exists(path + ".lock")
