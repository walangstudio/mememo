import json
import os
import re
import sqlite3
import subprocess
import sys
import time

import pytest

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

from mememo import cli, index, search, store, vectors  # noqa: E402

LONG = "\n\n".join(f"Paragraph {i} about routine release notes and build chores." * 3 for i in range(60))


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMEMO_HOME", str(tmp_path))
    return tmp_path


def write(rel, text):
    p = os.path.join(store.mem_root(), *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def test_buried_fact_in_long_file_is_found():
    write(
        "global/project_big.md",
        "---\ndescription: big project log\n---\n"
        + LONG
        + "\n\nThe ConPTY backend hangs on cmd ver under portable-pty 0.9.\n\n"
        + LONG,
    )
    con = index.connect()
    index.sweep(con)
    hits = search.search(con, "portable-pty ConPTY hangs")
    assert hits and "portable-pty 0.9" in hits[0]["body"]


def test_supersede_hides_old_card_but_keeps_it():
    old, _ = store.add_card("global", "db", "project", "Staging DB is on port 5433", "said by user")
    store.add_card("global", "db", "project", "Staging DB is on port 6543", "moved", supersedes=old)
    con = index.connect()
    index.sweep(con)
    live = search.search(con, "staging db port")
    assert [h["claim"] for h in live] == ["Staging DB is on port 6543"]
    everything = search.search(con, "staging db port", include_old=True)
    assert any(h["card_id"] == old and h["superseded"] for h in everything)


def test_deleted_file_stays_searchable_as_old_and_restorable():
    write("global/gone.md", "---\ndescription: gone\n---\nThe zebra deploy key rotates monthly.\n")
    con = index.connect()
    index.sweep(con)
    os.remove(os.path.join(store.mem_root(), "global", "gone.md"))
    index.sweep(con)
    assert not search.search(con, "zebra deploy key rotates")
    old = search.search(con, "zebra deploy key rotates", include_old=True)
    assert old and old[0]["current"] == 0
    index.restore_snapshot("global/gone.md")
    index.sweep(con)
    assert search.search(con, "zebra deploy key rotates")


def test_unrelated_prompt_injects_nothing():
    store.add_card("global", "ci", "feedback", "Run cargo clippy before every push", "user rule")
    con = index.connect()
    index.sweep(con)
    assert search.search(con, "write a haiku about autumn leaves") == []
    assert search.search(con, "cargo clippy before push")


def test_secret_is_refused():
    with pytest.raises(ValueError):
        store.add_card("global", "x", "project", "token", "key ghp_" + "a" * 36)


def test_normalize_remote_variants():
    for url in (
        "git@gh-kitty:walangstudio/Mememo.git",
        "https://github.com/walangstudio/mememo",
        "ssh://git@github.com/walangstudio/mememo.git",
    ):
        assert store.normalize_remote(url) == "walangstudio/mememo"


def run_hook(payload, env):
    hook = os.path.join(SRC, "mememo", "hook.py")
    r = subprocess.run(
        [sys.executable, "-I", "-S", hook],
        input=json.dumps(payload).encode(),
        capture_output=True,
        env=env,
        timeout=120,
    )
    assert r.returncode == 0
    return json.loads(r.stdout) if r.stdout else None


def test_hook_envelope_and_fail_open(home):
    env = {**os.environ, "MEMEMO_HOME": str(home)}
    assert run_hook({"hook_event_name": "UserPromptSubmit", "prompt": "anything at all"}, env) is None  # no DB yet
    store.add_card("global", "ci", "feedback", "Run cargo clippy before every push", "user rule")
    start = run_hook({"hook_event_name": "SessionStart", "source": "startup", "cwd": str(home)}, env)
    assert start["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert 'hook.py" add --type' in start["hookSpecificOutput"]["additionalContext"]
    out = run_hook(
        {
            "hook_event_name": "UserPromptSubmit",
            "prompt": "cargo clippy before push",
            "cwd": str(home),
            "session_id": "s1",
        },
        env,
    )
    assert "<mememo-recall>" in out["hookSpecificOutput"]["additionalContext"]
    again = run_hook(
        {
            "hook_event_name": "UserPromptSubmit",
            "prompt": "cargo clippy before push",
            "cwd": str(home),
            "session_id": "s1",
        },
        env,
    )
    assert again is None  # already injected this session


def test_prompt_with_nothing_in_memory_says_so_once_notes_were_shown_it_stays_quiet(home):
    from mememo import hook

    store.add_card("global", "ci", "project", "Osprey Gateway CI runs on Jenkins", "noted")
    store.add_card("global", "qa", "project", "Osprey Gateway QA is done by TestNest", "noted")
    store.add_card("global", "sl", "project", "The Egret Search team chats in the Slack channel #es-dev", "noted")
    swept()
    ask = {"cwd": str(home), "session_id": "s1"}
    assert hook._prompt({**ask, "prompt": "What VPN do we use?"}) == (search.NOTHING, 0)
    q = "What Slack channel does the Osprey Gateway team use?"
    hits = search.search(swept(), q, semantic=False)  # the Osprey near misses go, a note without the name stays
    assert [h["claim"] for h in hits] == ["The Egret Search team chats in the Slack channel #es-dev"]
    assert hook._prompt({**ask, "prompt": "ok"}) == ("", 0)
    text, n = hook._prompt({**ask, "prompt": "What CI does Osprey Gateway run on?"})
    assert n == 1 and "Jenkins" in text and "UNKNOWN" not in text
    assert hook._prompt({**ask, "prompt": "What CI does Osprey Gateway run on?"}) == ("", 0)  # shown already
    assert "never write a command or tool call as text" in search.PROTOCOL


def test_install_is_idempotent(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other"}]}]}}))
    for _ in range(2):
        cli.main(["install", "--settings", str(settings)])
    cfg = json.loads(settings.read_text())
    assert cfg["autoMemoryEnabled"] is False
    assert len(cfg["hooks"]["UserPromptSubmit"]) == 1
    assert len(cfg["hooks"]["Stop"]) == 2


def test_uninstall_restores_native_memory_and_keeps_other_hooks(tmp_path):
    settings = tmp_path / "settings.json"
    other = {"hooks": [{"type": "command", "command": "other"}]}
    settings.write_text(json.dumps({"model": "x", "hooks": {"Stop": [other]}}))
    cli.main(["install", "--settings", str(settings)])
    cli.main(["install", "--settings", str(settings)])
    cli.main(["uninstall", "--settings", str(settings)])
    assert json.loads(settings.read_text()) == {"model": "x", "hooks": {"Stop": [other]}}
    for before in ({"autoMemoryEnabled": True}, {"autoMemoryEnabled": False}):
        settings.write_text(json.dumps(before))
        cli.main(["install", "--settings", str(settings), "--keep-auto-memory"])
        cli.main(["uninstall", "--settings", str(settings)])
        assert json.loads(settings.read_text()) == before
        cli.main(["install", "--settings", str(settings)])
        cli.main(["uninstall", "--settings", str(settings)])
        assert json.loads(settings.read_text()) == before  # off before mememo stays off
    settings.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}}))
    cli.main(["install", "--settings", str(settings), "--keep-auto-memory"])
    cfg = json.loads(settings.read_text())
    shared = cfg["hooks"]["Stop"].pop()["hooks"] + cfg["hooks"]["Stop"][0]["hooks"]  # one entry, both hooks
    cfg["hooks"]["Stop"] = [{"hooks": shared}]
    settings.write_text("\ufeff" + json.dumps(cfg), encoding="utf-8")  # PowerShell writes a BOM
    cli.main(["uninstall", "--settings", str(settings)])
    assert json.loads(settings.read_text())["hooks"]["Stop"] == [{"hooks": [{"type": "command", "command": "mine"}]}]
    untouched = json.dumps({"autoMemoryEnabled": False, "hooks": {"Stop": [other]}}, indent=2)
    settings.write_text(untouched)
    with pytest.raises(SystemExit):
        cli.main(["uninstall", "--settings", str(settings)])
    assert settings.read_text() == untouched


def test_off_then_on_keeps_the_home_and_auto_memory_choice(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    settings = tmp_path / "claude" / "settings.json"
    work = tmp_path / "work-mem"
    work.mkdir()
    cli.main(["install", "--home", str(work), "--keep-auto-memory"])
    first = json.loads(settings.read_text())
    cli.main(["off"])
    assert json.loads(settings.read_text()) == {}
    cli.main(["on"])
    assert json.loads(settings.read_text()) == first
    cli.main(["on"])  # on while on changes nothing
    assert json.loads(settings.read_text()) == first


def test_off_after_a_2_4_0_install_gives_native_memory_back(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    cfg = {"hooks": cli.hooks_config(), "autoMemoryEnabled": False}  # what 2.4.0 wrote, with no state file
    settings.write_text(json.dumps(cfg))
    cli.main(["uninstall", "--settings", str(settings)])
    assert json.loads(settings.read_text()) == {}
    settings.write_text(json.dumps(cfg))
    cli.main(["install", "--settings", str(settings)])  # upgrading over it keeps the same way back
    cli.main(["uninstall", "--settings", str(settings)])
    assert json.loads(settings.read_text()) == {}


def test_a_failed_write_during_on_keeps_the_home(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    work = tmp_path / "work-mem"
    work.mkdir()
    cli.main(["install", "--home", str(work)])
    cli.main(["off"])
    real = cli._write_settings

    def full_disk(*_):
        raise OSError("disk full")

    monkeypatch.setattr(cli, "_write_settings", full_disk)
    with pytest.raises(OSError):
        cli.main(["on"])
    monkeypatch.setattr(cli, "_write_settings", real)
    cli.main(["on"])
    from mememo import binding

    home = binding._installed(str(tmp_path / "claude" / "settings.json"), None)[0]
    assert binding._same(home, work)


def test_settings_link_survives_and_backups_stay_five(tmp_path):
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text("{}")
    link = tmp_path / "settings.json"
    try:
        os.symlink(real, link)
    except OSError:
        pytest.skip("no symlink rights")
    cli.main(["install", "--settings", str(link)])
    assert os.path.islink(link) and "hook.py" in real.read_text()
    for _ in range(7):
        cli.main(["install", "--settings", str(link)])
    assert len([p for p in tmp_path.iterdir() if ".mememo-backup-" in p.name]) == 5


def test_install_refuses_a_malformed_settings_file(tmp_path):
    settings = tmp_path / "settings.json"
    bads = ['{"hooks": null}', '{"hooks": {"Stop": [1]}}', '{"hooks": {"Stop": [{"hooks": null}]}}', "[]", "", "{"]
    for bad in bads:
        settings.write_text(bad)
        for cmd in ("install", "uninstall"):
            with pytest.raises(SystemExit):
                cli.main([cmd, "--settings", str(settings)])
            assert settings.read_text() == bad
    settings.write_text('{"hooks": {}}', encoding="utf-16")
    with pytest.raises(SystemExit):
        cli.main(["install", "--settings", str(settings)])
    odd = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": 7}]}]}}
    settings.write_text(json.dumps(odd))
    cli.main(["install", "--settings", str(settings)])
    cli.main(["uninstall", "--settings", str(settings)])
    assert json.loads(settings.read_text()) == odd


def test_slash_command_turns_mememo_on_and_off(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    settings = tmp_path / "claude" / "settings.json"
    cli.main(["on"])
    slash = (tmp_path / "claude" / "commands" / "mememo.md").read_text()
    assert 'hook.py" slash $ARGUMENTS' in slash and "allowed-tools: Bash(" in slash
    capsys.readouterr()
    cli.main(["slash"])  # no argument: status, never hook mode waiting on stdin
    assert "mememo is on" in capsys.readouterr().out
    assert json.loads(settings.read_text())["autoMemoryEnabled"] is False
    cli.main(["off"])
    assert json.loads(settings.read_text()) == {}
    assert "auto memory back on" in capsys.readouterr().out
    assert (tmp_path / "claude" / "commands" / "mememo.md").exists()  # so /mememo on still works
    cli.main(["slash", "on"])
    cli.main(["slash", "off"])
    assert json.loads(settings.read_text()) == {}
    own = tmp_path / "claude" / "commands" / "mememo.md"
    own.write_text("my own command")
    cli.main(["on"])
    assert own.read_text() == "my own command"


def test_export_import_round_trip(tmp_path_factory, monkeypatch, capsys):
    cid, _ = store.add_card("global", "tools", "project", "Build with uv", "uv build")
    store.add_card("global", "memory", "project", "A topic called memory is a note, not an index", "kept")
    store.add_card("repos/acme/app", "ci", "project", "acme app CI runs on Jenkins", "noted")
    work = tmp_path_factory.mktemp("outside")
    claude = work / "claude-memory"
    claude.mkdir()
    (claude / "MEMORY.md").write_text("index")
    (claude / "prefs.md").write_text("# Prefs\n\nTabs, not spaces.")
    cli.main(["import", str(claude), "--lane", "dirs/proj-1234abcd"])
    os.makedirs(os.path.join(store.mem_root(), "Loose"))
    with open(os.path.join(store.mem_root(), "Loose", "hand.md"), "w") as f:
        f.write("# Hand made\n\nkept by export")
    out = work / "out"
    cli.main(["export", str(out)])
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*.md")) == [
        "Loose/hand.md",
        "dirs/proj-1234abcd/prefs.md",
        "global/memory.md",
        "global/tools.md",
        "repos/acme/app/ci.md",
    ]
    flat = work / "flat"
    cli.main(["export", str(flat), "--lane", "dirs/proj-1234abcd"])
    assert sorted(p.name for p in flat.iterdir()) == ["MEMORY.md", "prefs.md"]
    assert (flat / "MEMORY.md").read_text() == "- [prefs](prefs.md)\n"
    cli.main(["export", str(claude), "--lane", "global"])  # a Claude memory folder with its own index
    assert (claude / "MEMORY.md").read_text() == "index\n- [tools](tools.md)\n"
    cli.main(["export", str(claude), "--lane", "global"])
    assert (claude / "MEMORY.md").read_text() == "index\n- [tools](tools.md)\n"
    with pytest.raises(SystemExit):
        cli.main(["export", os.path.join(store.home(), "x")])
    with pytest.raises(SystemExit):
        cli.main(["export", str(flat), "--lane", "repos/no/such"])
    with pytest.raises(SystemExit):
        cli.main(["import", str(out), "--tree", "--lane", "global"])
    with pytest.raises(SystemExit):
        cli.main(["import", str(flat), "--tree"])  # one lane's files, not an export
    secret = work / "secret.txt"
    secret.write_text("private")
    try:
        os.symlink(secret, out / "global" / "linked.md")
    except OSError:
        pass  # no symlink rights on this Windows account

    monkeypatch.setenv("MEMEMO_HOME", str(work / "laptop"))
    capsys.readouterr()
    cli.main(["import", str(out), "--tree"])
    said = capsys.readouterr().out
    assert "imported 4 file(s)" in said and "skipped Loose/" in said
    (out / "global" / "tools.md").write_text("# Changed elsewhere")
    cli.main(["import", str(out), "--tree"])
    said = capsys.readouterr().out
    assert "imported 0 file(s)" in said and said.count("differs from") == 1 and "tools.md" in said
    assert not os.path.lexists(os.path.join(store.mem_root(), "global", "linked.md"))
    hits = search.search(swept(), "acme app CI Jenkins", semantic=False)
    assert hits and hits[0]["claim"] == "acme app CI runs on Jenkins"
    cli.main(["show", cid])
    assert "uv build" in capsys.readouterr().out


def test_heading_inside_card_body_stays_in_card():
    old, _ = store.add_card(
        "global", "tools", "project", "Install oldtool with pipx", "Run:\n# install\npipx install oldtool"
    )
    store.add_card("global", "tools", "project", "Install newtool with uv", "uv tool install newtool", supersedes=old)
    con = index.connect()
    index.sweep(con)
    assert not any("oldtool" in h["body"] for h in search.search(con, "pipx install oldtool tool"))


def test_hand_added_supersedes_is_applied():
    old, path = store.add_card("global", "db", "project", "Cache is redis 6", "said")
    new, _ = store.add_card("global", "db", "project", "Cache is redis 7", "said")
    con = index.connect()
    index.sweep(con)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace(f"id: {new} |", f"id: {new} | supersedes: {old} |"))
    index.sweep(con)
    assert [h["claim"] for h in search.search(con, "cache redis")] == ["Cache is redis 7"]


def test_stale_lock_is_recovered():
    _, path = store.add_card("global", "x", "project", "first fact", "")
    lock = path + ".lock"
    open(lock, "w").close()
    os.utime(lock, (0, 0))
    store.add_card("global", "x", "project", "second fact", "")  # a lock file nobody holds is just a file
    assert "second fact" in open(path, encoding="utf-8").read()


def test_restore_keeps_unswept_live_edit():
    write("global/n.md", "---\ndescription: n\n---\nversion one\n")
    index.sweep()
    write("global/n.md", "---\ndescription: n\n---\nversion two, not swept\n")
    index.restore_snapshot("global/n.md", 0)
    snaps = os.listdir(os.path.join(store.home(), "history", "global", "n.md"))
    texts = [open(os.path.join(store.home(), "history", "global", "n.md", s), encoding="utf-8").read() for s in snaps]
    assert any("version two" in t for t in texts)


def test_appends_fold_into_one_snapshot():
    for i in range(5):
        store.add_card("global", "grow", "project", f"fact number {i}", "")
        index.sweep()
    assert len(os.listdir(os.path.join(store.home(), "history", "global", "grow.md"))) == 1


def test_lane_is_validated_and_ids_are_unique():
    with pytest.raises(ValueError):
        store.add_card("../../etc", "x", "project", "claim", "")
    assert len({store.new_id() for _ in range(2000)}) == 2000


def test_relative_gitdir_worktree(tmp_path):
    main = tmp_path / "main" / ".git"
    (main / "worktrees" / "wt").mkdir(parents=True)
    (main / "config").write_text('[remote "origin"]\n\turl = git@github.com:owner/proj.git\n')
    (main / "worktrees" / "wt" / "commondir").write_text("../..")
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text("gitdir: ../main/.git/worktrees/wt\n")
    assert store.lane_for(str(wt)) == "repos/owner/proj"


def test_cli_prints_unicode_through_a_pipe(home):
    env = {**os.environ, "MEMEMO_HOME": str(home), "PYTHONPATH": SRC, "PYTHONIOENCODING": ""}

    def run(*a):
        return subprocess.run([sys.executable, "-m", "mememo", *a], capture_output=True, env=env, timeout=120)

    assert run("add", "--claim", "Deploy flow: build → test → ship", "--body", "arrows → everywhere").returncode == 0
    r = run("search", "deploy flow build test ship", "--full")
    assert r.returncode == 0 and "→" in r.stdout.decode("utf-8")


def test_compound_question_recalls_both_facts():
    store.add_card("global", "lh", "project", "Lighthouse production deploys to region eu-west-2", "GDPR")
    store.add_card("global", "lh", "project", "The lighthouse staging database is Postgres 16 on port 7000", "said")
    con = index.connect()
    index.sweep(con)
    q = "What database engine, version and port does lighthouse staging use, and which region does production deploy to?"
    claims = " ".join(h["claim"] for h in search.search(con, q))
    assert "eu-west-2" in claims and "port 7000" in claims


def test_hook_file_doubles_as_cli(home):
    env = {**os.environ, "MEMEMO_HOME": str(home)}
    hook = os.path.join(SRC, "mememo", "hook.py")
    r = subprocess.run(
        [sys.executable, "-I", "-S", hook, "add", "--claim", "CLI via hook path works"],
        capture_output=True,
        env=env,
        timeout=120,
    )
    assert r.returncode == 0 and b"saved m-" in r.stdout
    bad = subprocess.run(
        [sys.executable, "-I", "-S", hook, "show", "m-nope"], capture_output=True, env=env, timeout=120
    )
    assert bad.returncode != 0


def test_installed_commands_resolve_to_real_interpreters():
    assert os.path.exists(search.base_python())
    if os.name == "nt":
        assert search.base_python(windowed=True).endswith("pythonw.exe")
        assert os.path.exists(search.base_python(windowed=True))
    cmd = search.cli_command()
    assert cmd.startswith(f'"{search.base_python()}" -I -S ')
    exe, hook = cmd.split('" -I -S "')
    r = subprocess.run([exe.strip('"'), "-I", "-S", hook.strip('"'), "--version"], capture_output=True, timeout=120)
    assert r.returncode == 0 and r.stdout.strip()
    assert "pythonw.exe" in cli.hook_command() if os.name == "nt" else cli.hook_command() == cmd


def card(rel, cid, date, claim, body="noted", supersedes=None, type_="project", extra=""):
    """Append a card with a chosen date, as another day's session would have."""
    p = os.path.join(store.mem_root(), *rel.split("/"))
    head = "" if os.path.exists(p) else f"---\ndescription: {claim}\nmetadata:\n  type: {type_}\n---\n"
    link = f" | supersedes: {supersedes}" if supersedes else ""
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(f"{head}\n## {claim}\nid: {cid} | date: {date}{link}{extra}\n{body}\n")


def swept():
    con = index.connect()
    index.sweep(con)
    return con


def test_state_question_returns_the_newest_note():
    write(
        "global/project_rocket.md",
        "---\ndescription: rocket gateway\n---\n"
        + "\n\n".join(
            f"## Current state (as of 2026-01-0{i})\nrocket version 0.{i} current state rocket" for i in (1, 2)
        ),
    )
    write("global/other.md", "---\ndescription: other\n---\n## Current state\nThe current state and latest version.\n")
    card("global/rocket-a.md", "m-a1", "2026-03-01", "rocket v0.4.0 released")
    card("repos/o/rocket/rocket-b.md", "m-b1", "2026-06-01", "rocket v0.6.0 merged and tagged")
    card("global/rocket-rule.md", "m-c1", "2026-06-02", "rocket: never push on Friday", type_="feedback")
    con = swept()
    for q in ("what is the current state of rocket", "what version is rocket on", "rocket where did we stop?"):
        hits = search.search(con, q)
        assert hits and "v0.6.0" in hits[0]["claim"], q


def test_version_question_finds_the_subject_not_the_newest_project_note():
    card("global/db.md", "m-a1", "2026-01-01", "Pelican CRM databases were upgraded from PostgreSQL 14 to 16")
    for i, topic in enumerate(
        ("rate limit raised", "monitoring moved", "flags moved", "api deprecated", "owner moved")
    ):
        card(f"global/n{i}.md", f"m-b{i}", f"2026-02-0{i + 1}", f"Pelican CRM {topic}")
    con = swept()
    hits = search.search(con, "What PostgreSQL version does Pelican CRM use?", semantic=False)
    assert hits and "PostgreSQL 14 to 16" in hits[0]["claim"]


def test_subject_word_works_with_two_notes_and_never_empties_the_answer():
    card("global/db.md", "m-a1", "2026-01-01", "Pelican CRM databases were upgraded from PostgreSQL 14 to 16")
    card("global/rl.md", "m-a2", "2026-02-01", "Pelican CRM rate limit raised")
    q = "What PostgreSQL version does Pelican CRM use?"
    assert "PostgreSQL" in search.search(swept(), q, semantic=False)[0]["claim"]
    for i in range(5):
        card(f"global/d{i}.md", f"m-c{i}", f"2026-03-0{i + 1}", f"Pelican CRM deploy note {i}")
    card("global/sp.md", "m-d1", "2026-04-01", "Sparrow app tuned PostgreSQL buffers")
    card("global/db.md", "m-a3", "2026-05-01", "unrelated cleanup", supersedes="m-a1")
    assert search.search(swept(), q, semantic=False)  # no Pelican note names PostgreSQL: newest Pelican notes, not []


def test_subject_filter_keeps_the_rule_slot():
    for i in range(5):
        card(f"global/d{i}.md", f"m-c{i}", f"2026-03-0{i + 1}", f"Pelican CRM deploy note {i}")
    card("global/db.md", "m-a1", "2026-02-01", "Pelican CRM postgres upgraded to 16")
    card("global/r.md", "m-r1", "2026-01-01", "Always pin Pelican CRM release versions", type_="feedback")
    hits = search.search(swept(), "What is the current Pelican CRM postgres version?", semantic=False)
    assert "postgres upgraded" in hits[0]["claim"] and any(h["type"] == "feedback" for h in hits)


def test_keys_find_a_card_whose_claim_lacks_the_asked_word(capsys, monkeypatch):
    cli.main(["add", "--claim", "Heron Analytics talks to its database through Prisma 5", "--topic", "ha"])
    cli.main(
        ["add", "--claim", "Heron Analytics will ship a React Native app", "--keys", "Heron Analytics, Mobile Plan|x"]
    )
    con = swept()
    q = "What ORM does Heron Analytics use?"
    assert len(search.search(con, q, semantic=False, unknown=True)) == 2  # near misses, but no meaning measured
    monkeypatch.setattr(vectors, "lookup", lambda _q: [(s, 0.5) for (s,) in con.execute("select sha from chunks")])
    assert not search.search(con, q, unknown=True)  # near misses, each too far off in meaning
    monkeypatch.setattr(vectors, "lookup", lambda _q: None)
    cli.main(
        ["add", "--claim", "Heron Analytics talks to its database through Prisma 5", "--keys", "heron analytics, orm"]
    )
    hits = search.search(swept(), "What ORM does Heron Analytics use?", semantic=False)
    assert hits and "Prisma 5" in hits[0]["claim"] and "keys:" not in search.recall_block(hits)  # search only
    capsys.readouterr()
    cli.main(["search", "heron analytics orm"])
    assert "keys: heron analytics, orm" in capsys.readouterr().out
    assert "React Native" in search.search(swept(), "heron analytics mobile plan", semantic=False)[0]["claim"]
    assert "keys: heron analytics, mobile plan x\n" in open(os.path.join(store.mem_root(), "global", "notes.md")).read()


def test_a_named_project_never_ties_with_its_sibling():
    card("global/a.md", "m-a1", "2026-01-01", "The primary database of Heron ERP is MySQL 8.0")
    card("global/a.md", "m-a2", "2026-01-02", "Heron ERP talks to its database through Django ORM")
    card("global/a.md", "m-a3", "2026-01-03", "The Heron Analytics team chats in the Slack channel #ha-dev")
    card("global/a.md", "m-a4", "2026-01-04", "Heron Analytics runs on Java 21")
    card("global/a.md", "m-a5", "2026-01-05", "Heron ERP product analytics use Segment")
    card("global/r.md", "m-r1", "2026-01-06", "Heron rule: never change the ORM on a Friday", type_="feedback")
    con = swept()
    # the sibling's note stays, as main returns it, but below everything else
    hits = search.search(con, "What ORM does Heron Analytics use?", semantic=False)
    assert [h["card_id"] for h in hits] == ["m-r1", "m-a2"]
    assert "Django" in search.search(con, "What ORM does Heron ERP use?", semantic=False)[0]["claim"]
    ts = ["product", "analytics", "heron"]
    assert search._names(con, "the product analytics of Heron Analytics", ts) == {("heron", "analytics"): True}
    assert search._names(con, "Heron Analytics product analytics", ts) == {("heron", "analytics"): False}
    assert search._names(con, "the product analytics of heron analytics", ts) == {}
    assert not search._phrase(" heron storage ", "heron", "store")
    assert search._phrase(" heron stores ", "heron", "store") and search._phrase(" heron note ", "heron", "notes")
    assert search._phrase(" heron processes ", "heron", "process")


def test_a_name_only_an_unrelated_note_capitalizes_does_not_hide_the_answer(home):
    from mememo import hook

    card("global/rel.md", "m-a1", "2026-11-01", "mememo v0.9 released, changelog notes are in CHANGELOG.md")
    card(
        "global/other.md", "m-a2", "2026-11-02", "Sparrow docs site", "Sparrow publishes its Release Notes page weekly"
    )
    con = swept()
    q = "where are the mememo release notes kept?"
    assert "CHANGELOG" in search.search(con, q, semantic=False)[0]["claim"]
    text, n = hook._prompt({"cwd": str(home), "prompt": q})
    assert n and "CHANGELOG" in text and "UNKNOWN" not in text


def test_a_named_subject_close_in_meaning_answers_without_an_asked_word(monkeypatch):
    from mememo import vectors

    card("global/a.md", "m-a1", "2026-01-01", "Heron Analytics runs on Java 21")
    card("global/a.md", "m-a2", "2026-01-02", "The team of Heron Analytics sits in Berlin")
    con = swept()
    sha = {c: s for s, c in con.execute("select sha, card_id from chunks")}
    q = "What programming language does Heron Analytics use?"
    # cosines measured with mdbr-leaf-ir: the near miss shares only the name, yet clears COS_MIN
    monkeypatch.setattr(vectors, "lookup", lambda _q: [(sha["m-a1"], 0.579), (sha["m-a2"], 0.511)])
    assert [h["card_id"] for h in search.search(con, q)] == ["m-a1", "m-a2"]  # the near miss only after it


def test_a_name_ranks_a_sibling_last_and_drops_nothing_beside_an_answer():
    card("global/rel.md", "m-a1", "2026-11-01", "mememo v0.9 released, changelog notes are in CHANGELOG.md")
    card("global/r.md", "m-r1", "2026-11-02", "Always read Release Notes before changing mememo", type_="feedback")
    card("global/a.md", "m-a2", "2026-11-01", "The team of Heron Analytics sits in Berlin")
    card("global/b.md", "m-a3", "2026-11-02", "Heron ERP uses Prisma as its ORM")
    con = swept()
    hits = search.search(con, "where are the mememo release notes kept?", semantic=False)
    assert "m-a1" in [h["card_id"] for h in hits]
    hits = search.search(con, "What ORM does Heron Analytics use?", semantic=False)
    assert [h["card_id"] for h in hits] == ["m-a2", "m-a3"]  # the sibling ("Heron ERP") last
    for q in ("what orm does heron analytics use?", "heron analytics orm?", "Heron Analytics uses which ORM?"):
        assert "m-a3" in [h["card_id"] for h in search.search(con, q, semantic=False)], q  # as main
    card("global/c.md", "m-a4", "2026-11-03", "Heron uses Segment for product analytics")
    assert "m-a3" in [
        h["card_id"] for h in search.search(swept(), "what orm does heron analytics use?", semantic=False)
    ]


def test_a_title_cased_common_phrase_still_finds_the_note():
    card("global/k.md", "m-k1", "2026-11-01", "Deploy keys for zebra rotate monthly")
    card("global/rel.md", "m-a1", "2026-11-01", "mememo v0.9 released, changelog notes are in CHANGELOG.md")
    card(
        "global/other.md", "m-a2", "2026-11-02", "Sparrow docs site", "Sparrow publishes its Release Notes page weekly"
    )
    card("global/z.md", "m-z1", "2026-11-01", "Zebra database listens on port 5433")
    card("global/f.md", "m-f1", "2026-11-01", "Firewall: all database ports are closed to the internet")
    con = swept()
    for q, want in (
        ("Deploy Key rotation for zebra?", "m-k1"),
        ("How often does the Deploy Key for zebra rotate?", "m-k1"),
        ("Release Notes for mememo are kept where?", "m-a1"),
        ("Where are the Release Notes for mememo?", "m-a1"),
        ("Database Port for zebra?", "m-z1"),
    ):
        assert want in [h["card_id"] for h in search.search(con, q, semantic=False)], q


def test_a_name_only_the_keys_carry_still_counts(capsys):
    cli.main(["add", "--claim", "Uses Prisma 5 as its ORM", "--keys", "heron analytics, orm"])
    cli.main(["add", "--claim", "Heron ERP uses Django ORM", "--keys", "heron erp, orm"])
    hits = search.search(swept(), "What ORM does Heron Analytics use?", semantic=False)
    assert [h["claim"] for h in hits] == ["Uses Prisma 5 as its ORM", "Heron ERP uses Django ORM"]


def test_a_note_without_the_name_is_never_dropped():
    card("global/a.md", "m-a1", "2026-11-01", "Heron uses Prisma as its ORM")
    card("global/b.md", "m-a2", "2026-11-02", "Heron API rate limit is 100 rps")
    card("global/c.md", "m-z1", "2026-11-01", "Zebra listens on port 5433")
    card("global/d.md", "m-z2", "2026-11-02", "zebra app icons live in assets/icons")
    card("global/e.md", "m-z3", "2026-11-02", "The Zebra Service runbook lists every port forward")
    con = swept()
    for q, want in (
        ("Heron API uses which ORM?", ["m-a1"]),
        ("What ORM does the Heron API use?", ["m-a1", "m-a2"]),
        ("What port does the Zebra App listen on?", ["m-z1"]),
        ("what port does the zebra service listen on?", ["m-z1", "m-z3"]),
    ):
        assert [h["card_id"] for h in search.search(con, q, semantic=False)] == want, q


def test_an_unrelated_page_with_the_name_does_not_hide_the_answer():
    card("global/rel.md", "m-a1", "2026-11-01", "mememo v0.9 released, changelog notes are in CHANGELOG.md")
    card("global/other.md", "m-a2", "2026-11-02", "Sparrow docs site", "Sparrow Release Notes are kept on GitHub")
    hits = search.search(swept(), "Where are the mememo release notes kept?", semantic=False)
    assert [h["card_id"] for h in hits] == ["m-a1", "m-a2"]  # a name only a hit writes reorders nothing


@pytest.mark.parametrize(
    "notes, prompts",
    [
        (
            ["Zebra prod deploys need the VPN and run make ship-prod", "Deployed Zebra 2.1 to prod on 2026-11-01"],
            ["Deploy Zebra to prod"],
        ),
        (
            ["Zebra auth module uses JWT with a 15 minute expiry", "Refactor Zebra billing module after the Q4 freeze"],
            ["Refactor Zebra auth module", "refactor zebra auth module"],
        ),
        (
            ["Pelican database is Postgres 14 on RDS", "Do not migrate Pelican database schemas on Fridays"],
            ["Migrate Pelican database to Postgres 16"],
        ),
        (
            ["Zebra staging deploys go through make ship", "Deploy Zebra on Fridays only after staging smoke tests"],
            ["how do i deploy zebra to staging?"],
        ),
        (
            ["Zebra listens on port 5433", "Firewall: all database ports are closed to the internet"],
            ["Database Port for zebra?", "What is the Database Port for zebra?"],
        ),
    ],
)
def test_a_prompt_opening_with_a_verb_and_a_name_keeps_the_answer(notes, prompts):
    for i, claim in enumerate(notes):
        card(f"global/n{i}.md", f"m-n{i}", "2026-11-0%d" % (i + 1), claim)
    con = swept()
    for q in prompts:
        assert "m-n0" in [h["card_id"] for h in search.search(con, q, semantic=False)], q


def test_a_state_question_puts_the_named_note_first():
    card("global/a.md", "m-h1", "2026-10-01", "Heron Analytics status: migration to Postgres half done")
    card("global/b.md", "m-x1", "2026-11-05", "Heron team moved product analytics to Segment")
    hits = search.search(swept(), "What is the current status of Heron Analytics?", semantic=False)
    assert [h["card_id"] for h in hits] == ["m-h1", "m-x1"]


def test_a_named_answer_is_taken_before_other_projects_notes():
    for i, p in enumerate(
        ("Egret Search", "Pelican CRM", "Heron ERP", "Heron Analytics", "Pelican Mobile", "Egret Portal")
    ):
        claim, keys = f"{p} static assets are served through Akamai", f" | keys: {p}, static assets cdn, serves"
        card(f"global/s{i}.md", f"m-s{i}", "2026-07-01", claim, extra=keys)
    card("global/o.md", "m-o1", "2026-11-04", "Osprey Gateway went back from Akamai to Cloudflare for the CDN")
    for i in range(12):  # near misses that make the name common
        card(f"global/g{i}.md", f"m-g{i}", "2026-07-01", f"Osprey Gateway fact number {i} about its gateway")
    hits = search.search(swept(), "What CDN serves Osprey Gateway static assets?", semantic=False)
    assert hits[0]["card_id"] == "m-o1"


def test_a_state_question_finds_its_subject_among_the_named_notes():
    card("global/a.md", "m-p1", "2026-07-25", "Pelican CRM moved the runtime from Node 20 to Python 3.13")
    for i, what in enumerate(("on-call paging uses Splunk", "sprint length is three weeks", "backups run at 23:00")):
        card(f"global/p{i}.md", f"m-p{i + 2}", f"2026-11-1{i}", f"Pelican CRM {what}")
    card("global/m.md", "m-m1", "2026-11-20", "Pelican Mobile runs on the Python 3.12 runtime")
    card("global/n.md", "m-m2", "2026-11-21", "Pelican Mobile ships every two weeks")
    hits = search.search(swept(), "What runtime version does Pelican CRM run on?", semantic=False)
    assert hits[0]["card_id"] == "m-p1"


ZEBRA_DEPLOYS = [
    ("global/a.md", "m-a1", "2026-11-01", "Zebra prod deploys need the VPN and run make ship-prod"),
    ("global/b.md", "m-a2", "2026-11-02", "Deployed Zebra 2.1 to prod on 2026-11-01"),
]
PELICAN_STAGING = [
    ("global/p.md", "m-a1", "2025-03-01", "Pelican CRM staging database moved to port 7000"),
    ("global/p.md", "m-a2", "2025-04-01", "Pelican CRM staging cache moved to Redis 7"),
    ("global/p.md", "m-a3", "2026-11-01", "Pelican CRM v3.2 released"),
]


@pytest.mark.parametrize(
    "cards, prompt, lane, k, want",
    [
        (ZEBRA_DEPLOYS, "Deploy Zebra safely", None, 6, ["m-a1", "m-a2"]),
        (ZEBRA_DEPLOYS, "Deploy Zebra to production", None, 6, ["m-a1", "m-a2"]),
        (
            [
                ("global/a.md", "m-a1", "2026-11-01", "Zebra database listens on port 5433"),
                ("global/b.md", "m-a2", "2026-11-01", "Pelican database port is 6000"),
            ],
            "Database Port number?",
            None,
            6,
            ["m-a1", "m-a2"],
        ),
        (
            [("zebra/db.md", "m-a1", "2026-11-01", "Database port is 5433")],
            "Database Port for zebra?",
            "zebra",
            6,
            ["m-a1"],
        ),
        (
            [("zebra/db.md", "m-a1", "2026-11-01", "Database port is 5433")],
            "What is the Database Port for zebra?",
            "zebra",
            6,
            ["m-a1"],
        ),
        (
            [
                ("zebra/db.md", "m-a1", "2026-11-01", "Deploy key is ed25519 and lives in 1Password"),
                ("global/x.md", "m-a2", "2026-11-01", "Pelican rotates its Deploy Key monthly"),
            ],
            "What Deploy Key does zebra use?",
            "zebra",
            6,
            ["m-a1"],
        ),
        (
            [
                ("global/a.md", "m-a1", "2026-11-01", "Heron Analytics team sits in Berlin"),
                ("global/b.md", "m-a2", "2026-11-01", "Heron ORM is Prisma across all services"),
            ],
            "What ORM does Heron Analytics use?",
            None,
            6,
            ["m-a2"],
        ),
        (
            [
                ("global/a.md", "m-a1", "2026-11-01", "Heron Analytics ORM migrations run nightly"),
                ("global/b.md", "m-a2", "2026-11-01", "Heron ORM is Prisma across all services"),
            ],
            "What ORM does Heron Analytics use?",
            None,
            6,
            ["m-a2"],
        ),
        (
            [
                ("global/a.md", "m-a1", "2026-11-01", "Heron uses Prisma ORM for analytics"),
                ("global/a.md", "m-a2", "2026-11-01", "Heron Analytics ORM migration planning for the next quarter"),
                ("global/a.md", "m-a3", "2026-11-01", "Heron Analytics ORM training session scheduled for next month"),
            ],
            "What ORM does Heron Analytics use?",
            None,
            6,
            ["m-a1"],
        ),
        (
            PELICAN_STAGING + [("global/ops.md", "m-a4", "2026-11-02", "Pelican CRM backup schedule changed")],
            "What is the current Pelican CRM version on staging?",
            None,
            20,
            ["m-a3"],
        ),
    ],
)
def test_a_note_main_returns_is_never_dropped(cards, prompt, lane, k, want):
    for c in cards:
        card(*c)
    got = [h["card_id"] for h in search.search(swept(), prompt, lane=lane, k=k, semantic=False)]
    assert set(want) <= set(got), got


def test_a_name_found_only_in_a_superseded_note_is_not_a_name():
    card("global/a.md", "m-a1", "2026-11-01", "Zebra rotates its SSH key monthly")
    card("global/b.md", "m-a2", "2026-10-01", "Deploy Key rotation for zebra is manual")
    card("global/b.md", "m-a3", "2026-10-02", "Zebra moved to GitHub Apps", supersedes="m-a2")
    q = "What is the Deploy Key for zebra?"
    assert search._names(swept(), q, search.terms(q)) == {}


def test_add_supersedes_a_live_card_with_the_same_subject_and_attribute_keys(capsys):
    def add(claim, keys, *extra):
        cli.main(["add", "--claim", claim, "--keys", keys, "--topic", "db", *extra])
        out = capsys.readouterr().out
        return out.split()[1], out

    a, _ = add("Heron Analytics talks to its database through ActiveRecord", "heron analytics, orm, database")
    erp, _ = add("Heron ERP talks to its database through Django ORM", "heron erp, orm")
    rule, _ = add(
        "Always review Heron Analytics ORM migrations", "heron analytics, orm", "--type", "feedback", "--topic", "r"
    )
    other, _ = add("Heron Analytics ORM migrations live in db/migrate", "heron analytics, orm", "--lane", "dirs/x-1")
    side, _ = add("Someone suggested Drizzle for Heron Analytics; not adopted", "heron analytics, orm proposal")
    b, out = add("Heron Analytics talks to its database through Prisma 5", "Heron Analytics, ORM, data access")
    assert f"supersedes {a} " in out and "same subject and attribute keys" in out and f"--undo {b} {a}" in out
    c, out = add("Heron Analytics moved the ORM to Drizzle", "heron analytics, orm", "--no-supersede")
    assert "same subject" not in out
    hidden = {r[0] for r in swept().execute("select card_id from chunks where superseded=1")}
    assert hidden == {a}
    d, out = add("Heron Analytics went back to Prisma 5", "heron analytics, orm")
    assert f"supersedes {b} " in out and f"supersedes {c} " in out and erp not in out and side not in out
    hidden = {r[0] for r in swept().execute("select card_id from chunks where superseded=1")}
    assert hidden == {a, b, c} and not {erp, rule, other, side} & hidden


def test_add_lists_a_same_slot_card_with_more_than_its_claim_instead_of_hiding_it(capsys):
    cli.main(
        ["add", "--claim", "Zebra listens on port 5433", "--body", "The admin port is 9000", "--keys", "zebra, port"]
    )
    old = capsys.readouterr().out.split()[1]
    cli.main(["add", "--claim", "Zebra listens on port 6543", "--keys", "zebra, port"])
    out = capsys.readouterr().out
    assert (
        "possible older versions" in out and old in out and "still-true facts" in out and f"supersedes {old}" not in out
    )
    assert not swept().execute("select 1 from chunks where superseded=1").fetchone()


def test_add_saves_when_another_add_holds_the_lock_and_a_keyless_add_never_waits(capsys, home):
    done = held(store.adding())
    cli.main(["add", "--claim", "Kiwi deploys on Fridays", "--keys", "kiwi, deploy day"])
    out, err = capsys.readouterr()
    assert out.startswith("saved ") and "not checked" in err
    with pytest.raises(SystemExit, match="nothing to supersede"):  # a wrong link is still refused
        cli.main(["add", "--claim", "Kiwi deploys daily", "--keys", "kiwi, deploy day", "--supersedes", "m-nope"])
    capsys.readouterr()
    cli.main(["add", "--claim", "Kiwi deploys from main"])  # no keys: it never asks for the lock still held
    out, err = capsys.readouterr()
    assert out.startswith("saved ") and "not checked" not in err
    done.set()


def test_a_locked_topic_file_fails_the_add_without_blaming_the_add_lock(capsys):
    os.makedirs(os.path.join(store.mem_root(), "global"))
    done = held(os.path.join(store.mem_root(), "global", "notes.md"))
    with pytest.raises(SystemExit, match="notes.md.klock"):
        cli.main(["add", "--claim", "Kiwi deploys on Fridays", "--keys", "kiwi, deploy day"])
    assert "not checked" not in capsys.readouterr().err
    done.set()


def test_a_rule_and_a_fact_with_the_same_keys_never_hide_each_other(capsys):
    def add(*args):
        cli.main(["add", *args])
        return capsys.readouterr().out.split()[1]

    fact = add(
        "--claim", "Heron Analytics talks to its database through ActiveRecord", "--keys", "heron analytics, orm"
    )
    rule = add(
        "--claim",
        "Always ask before changing the Heron Analytics ORM",
        "--keys",
        "heron analytics, orm",
        "--type",
        "feedback",
    )
    add("--claim", "Heron Analytics talks to its database through Prisma 5", "--keys", "heron analytics, orm")
    rows = dict(swept().execute("select card_id, superseded from chunks"))
    assert rows[fact] == 1 and rows[rule] == 0
    assert dict(swept().execute("select card_id, type from chunks"))[rule] == "feedback"
    card("global/notes.md", "m-f1", "2026-01-01", "A hand-typed rule", extra=" | type: Feedback")
    assert dict(swept().execute("select card_id, type from chunks"))["m-f1"] == "feedback"
    store.add_card("global", "r", "feedback", "Always ask before changing the Heron ERP ORM", "", keys="heron erp, orm")
    erp = add("--claim", "Heron ERP uses Django ORM", "--keys", "heron erp, orm", "--topic", "r")
    rows = dict(swept().execute("select card_id, superseded from chunks"))
    assert not any(v for k, v in rows.items() if k != fact) and erp in rows


def test_an_index_from_before_keys_is_upgraded(home):
    con = sqlite3.connect(os.path.join(home, "index.db"))
    con.executescript(
        "create table chunks(id integer primary key, sha text unique, path text, lane text, type text, card_id text,"
        " supersedes text, date text, src text, claim text, body text, current int default 1,"
        " superseded int default 0, first_seen real, last_seen real);"
        "create virtual table fts using fts5(claim, body, content='chunks', content_rowid='id');"
        "pragma user_version=5;"
    )
    con.close()
    card("global/a.md", "m-a1", "2026-01-01", "Heron Analytics will ship a React Native app")
    with open(os.path.join(store.mem_root(), "global", "a.md"), "a", encoding="utf-8") as f:
        f.write("\n## Heron ERP ships no app\nid: m-a2 | date: 2026-01-02 | keys: heron erp, mobile plan\nnoted\n")
    assert "Heron ERP" in search.search(swept(), "heron mobile plan", semantic=False)[0]["claim"]


def test_a_prompt_on_an_index_from_before_keys_still_recalls(home):
    from mememo import hook

    card("global/a.md", "m-a1", "2026-01-01", "zebra deploy key rotates monthly")
    con = sqlite3.connect(os.path.join(home, "index.db"))
    con.executescript(
        "create table chunks(id integer primary key, sha text unique, path text, lane text, type text, card_id text,"
        " supersedes text, date text, src text, claim text, body text, current int default 1,"
        " superseded int default 0, first_seen real, last_seen real);"
        "create virtual table fts using fts5(claim, body, content='chunks', content_rowid='id');"
        "insert into chunks(id, sha, path, lane, type, card_id, date, claim, body) values(1, 's', 'global/a.md',"
        " 'global', 'project', 'm-a1', '2026-01-01', 'zebra deploy key rotates monthly', 'noted');"
        "insert into fts(rowid, claim, body) values(1, 'zebra deploy key rotates monthly', 'noted');"
        "pragma user_version=5;"
    )
    con.close()
    text, n = hook._prompt({"cwd": str(home), "prompt": "zebra deploy key rotates"})
    assert n == 1 and "rotates monthly" in text


def test_an_incidental_subject_word_reorders_but_never_drops_the_newest_version():
    card("global/a.md", "m-a1", "2025-03-01", "Pelican CRM staging database moved to port 7000")
    card("global/b.md", "m-a2", "2026-11-01", "Pelican CRM v3.2 released")
    card("global/c.md", "m-a3", "2026-10-01", "Pelican CRM v3.1 released")
    hits = search.search(swept(), "What is the current Pelican CRM version on staging?", semantic=False)
    assert [h["card_id"] for h in hits[:2]] == ["m-a1", "m-a2"]


def test_a_long_entry_is_left_out_not_the_notes_after_it(home):
    from mememo import hook

    keys = store.clean_keys(", ".join(f"word{i}" for i in range(100)))
    assert len(keys) <= store.KEYS_MAX and keys.endswith(f"word{keys.count(',')}")
    store.add_card("global", "a", "project", "Zebra tuning " + "padding " * 500, "", keys="zebra, tuning")
    store.add_card("global", "b", "project", "Zebra tuning uses the fast profile", "")
    swept()
    text, n = hook._prompt({"cwd": str(home), "session_id": "s1", "prompt": "zebra tuning"})
    assert n == 1 and "fast profile" in text and "padding" not in text
    with open(hook._seen_file("s1")) as f:
        assert [m for m in f.read().split() if m[2] in "!~"] == [
            "0:!" + search.search(swept(), "fast profile")[0]["id"]
        ]


def test_an_index_whose_fts_has_keys_gets_mains_fts_back(home):
    card("global/a.md", "m-a1", "2026-01-01", "zebra deploy key rotates monthly")
    con = swept()
    con.executescript(
        "drop table fts; create virtual table fts using fts5(claim, body, keys, content='chunks', content_rowid='id');"
        "insert into fts(fts) values('rebuild');"
    )
    con.close()
    con = swept()
    assert index._columns(con, "fts") == {"claim", "body"} and "keys" in index._columns(con, "fts_k")
    assert [h["card_id"] for h in search.search(con, "zebra deploy key", semantic=False)] == ["m-a1"]


def test_a_capitalized_verb_before_a_name_does_not_hide_the_name():
    card("global/a.md", "m-a1", "2026-11-01", "Deployed Heron Analytics to fly.io")
    q = "Why did Deploy Heron Analytics fail?"
    assert ("heron", "analytics") in search._names(swept(), q, search.terms(q))


def test_a_note_only_main_returns_keeps_its_place():
    picked = [{"id": i, "type": "project"} for i in "abc"]
    con = swept()
    runs = iter([picked, [picked[1], picked[2]]])  # own left out main's first
    orig = search._take
    try:
        search._take = lambda hits, k, floor=0: next(runs)
        card("global/a.md", "m-a1", "2026-11-01", "zebra port")
        out = search.search(con, "zebra port", semantic=False)
    finally:
        search._take = orig
    assert [h["id"] for h in out] == ["a", "b", "c"]


def test_a_state_question_main_answers_by_meaning_is_answered_by_meaning(monkeypatch):
    card("global/orm.md", "m-a1", "2026-03-01", "Uses Prisma 5 for data access", extra=" | keys: heron analytics, orm")
    card(
        "global/dl.md",
        "m-a2",
        "2026-11-20",
        "HA switched its data layer to Drizzle",
        "Prisma is gone, Drizzle everywhere.",
    )
    con = swept()
    sha = {c: s for s, c in con.execute("select sha, card_id from chunks")}
    monkeypatch.setattr(vectors, "lookup", lambda _q: [(sha["m-a2"], 0.61), (sha["m-a1"], 0.50)])
    hits = search.search(con, "What is the current Heron Analytics ORM?")
    assert [h["card_id"] for h in hits] == ["m-a2", "m-a1"]  # main finds no newest note by words, so asks by meaning


def test_a_state_answer_found_by_keys_leads_what_main_finds_by_meaning(monkeypatch):
    for i in range(4):
        card(
            f"global/k{i}.md",
            f"m-k{i}",
            f"2026-0{i + 1}-01",
            f"Release 4.{i} shipped to customers",
            extra=" | keys: pelican crm, version",
        )
    for i in range(6):
        card(f"global/z{i}.md", f"m-z{i}", "2026-05-01", f"Unrelated note {i} about the office plants")
    con = swept()
    cos = {s: 0.3 if c.startswith("m-k") else 0.6 for s, c in con.execute("select sha, card_id from chunks")}
    monkeypatch.setattr(vectors, "lookup", lambda _q: list(cos.items()))
    got = [h["card_id"] for h in search.search(con, "What is the current Pelican CRM version?")]
    assert got[0] == "m-k3" and {f"m-z{i}" for i in range(6)} <= set(got) and len(got) <= 8


def test_asked_by_meaning_a_sibling_still_goes_last(monkeypatch):
    card("global/a.md", "m-a1", "2026-05-01", "Uses Drizzle for data access", extra=" | keys: heron analytics, orm")
    card("global/e.md", "m-e1", "2026-06-01", "Heron ERP moved to Django 5")
    card("global/f.md", "m-f1", "2026-04-01", "The data layer was rewritten in spring")
    con = swept()
    cos = {s: {"m-e1": 0.7, "m-f1": 0.6, "m-a1": 0.5}[c] for s, c in con.execute("select sha, card_id from chunks")}
    monkeypatch.setattr(vectors, "lookup", lambda _q: list(cos.items()))
    got = [h["card_id"] for h in search.search(con, "What is the current Heron Analytics ORM?")]
    assert got[-1] == "m-e1" and "m-f1" in got


def test_the_block_shows_all_main_shows_before_anything_else():
    card("global/ports.md", "m-a1", "2026-11-01", "Heron listens on port 5433 behind the load balancer", "From 5432.")
    for i, what in enumerate(
        [
            "firewall rule for the listen port is open",
            "port forward goes through the bastion",
            "health check hits the listen port",
            "listen port is HERON_PORT in compose",
        ]
    ):
        card(f"global/n{i}.md", f"m-b{i}", "2026-10-01", f"Heron {what}", "noted")
    for i in (1, 2):
        card(
            f"global/run{i}.md",
            f"m-x{i}",
            "2026-09-01",
            f"Operations runbook part {i}",
            "Step by step runbook text without the asked words. " * 28,
            extra=" | keys: heron analytics, port, listen",
        )
    con = swept()
    # what origin/main shows for this prompt, written down from a run of main: three claims with their bodies, a fourth
    main_shows = [
        "[m-b3 project 2026-10-01 ",
        "] Heron listen port is HERON_PORT in compose\nnoted\n",
        "[m-b2 project 2026-10-01 ",
        "] Heron health check hits the listen port\nnoted\n",
        "[m-b0 project 2026-10-01 ",
        "] Heron firewall rule for the listen port is open\nnoted\n",
        "[m-a1 project 2026-11-01 ",
        "] Heron listens on port 5433 behind the load balancer",
    ]
    block = search.recall_block(search.search(con, "What port does Heron Analytics listen on?", semantic=False))
    assert [x for x in main_shows if x not in block] == [] and "keys:" not in block


@pytest.mark.parametrize(
    "q",
    [
        "What database does Heron Analytics use?",
        "Who owns Heron Analytics?",
        "Describe Heron Analytics",
        "Can you summarize Heron Analytics for me?",
        "Remind me what Heron Analytics is",
    ],
)
def test_without_meaning_a_note_naming_the_subject_is_never_hidden(home, q):
    from mememo import hook

    card("global/heron.md", "m-a1", "2026-11-01", "Heron Analytics runs on PostgreSQL 15", "Primary in eu-west-1.")
    card("global/heron.md", "m-a2", "2026-11-02", "Heron Analytics is the reporting product, owned by Dana", "Repo x")
    swept()
    text, n = hook._prompt({"cwd": str(home), "prompt": q})
    assert "m-a1" in text and "m-a2" in text and "UNKNOWN" not in text


def test_an_extra_shown_without_its_body_comes_back_whole_later_in_the_session(home):
    from mememo import hook

    for i in range(3):
        store.add_card("global", f"t{i}", "project", f"Zebra tuning padding {i}", f"Configuration detail {i}")
    store.add_card(
        "global",
        "rt",
        "project",
        "Zebra runtime uses Python 3.14",
        "Runtime flag is PYTHONUTF8=1.",
        keys="zebra, tuning",
    )
    swept()
    ask = {"cwd": str(home), "session_id": "s1"}
    first, _ = hook._prompt({**ask, "prompt": "zebra tuning"})
    assert "Configuration detail 0" in first
    second, _ = hook._prompt({**ask, "prompt": "Zebra runtime"})
    assert "PYTHONUTF8=1" in second  # as main shows it: the first prompt gave the runtime claim at most, no body


def heron_ports_and_orm():
    for i, what in enumerate(("listens on port 5433", "opens port 5433 in the firewall", "checks the listen port")):
        store.add_card("global", f"p{i}", "project", f"Heron Analytics {what}", "noted")
    body = "Schema lives in db/schema.prisma. Migrate with `make db-migrate`, never on staging."
    store.add_card(
        "global", "orm", "project", "Prisma 5 is the data access layer", body, keys="heron analytics, orm, port"
    )
    swept()


def test_an_extra_shown_as_its_claim_comes_back_only_with_its_body(home):
    from mememo import hook

    heron_ports_and_orm()
    ask = {"cwd": str(home), "session_id": "s1"}
    first, _ = hook._prompt({**ask, "prompt": "What port does Heron Analytics listen on?"})
    assert "Prisma 5" in first and "make db-migrate" not in first  # an extra, its claim alone
    hook._prompt({**ask, "prompt": "Which firewall port does Heron Analytics open?"})
    with open(hook._seen_file("s1")) as f:
        assert f.read().split().count("0:~" + search.search(swept(), "Prisma 5")[0]["id"]) == 1  # not its claim again
    second, _ = hook._prompt({**ask, "prompt": "What ORM does Heron Analytics use?"})  # only its keys say orm
    assert "make db-migrate" in second
    third, _ = hook._prompt({**ask, "prompt": "What ORM does Heron Analytics use?"})
    assert "Prisma 5" not in third


def zebra_runtime():
    for i in range(3):
        store.add_card("global", f"t{i}", "project", f"Zebra tuning padding {i}", f"detail {i}")
    for i in range(2):
        store.add_card("global", f"r{i}", "project", f"Zebra runtime {i}", f"runtime detail {i}")
    store.add_card("global", "rt", "project", "Zebra tuning runtime uses Python 3.14", "Runtime flag is PYTHONUTF8=1.")
    store.add_card("global", "su", "project", "Supplemental runtime setup", "see the runbook", keys="zebra, runtime")
    swept()


def test_prompts_of_one_session_take_turns_on_its_state(home, monkeypatch):
    import threading

    from mememo import hook

    zebra_runtime()
    real, inside, go, out, read = hook._marks, threading.Event(), threading.Event(), {}, {}

    def paused(*a):  # B stops right after reading the session state
        marks = read[threading.current_thread().name] = real(*a)
        if threading.current_thread().name == "B":
            inside.set()
            go.wait(5)
        return marks

    monkeypatch.setattr(hook, "_marks", paused)
    ask = {"cwd": str(home), "session_id": "s1"}
    run = {
        q: threading.Thread(target=lambda q=q, n=n: out.update({n: hook._prompt({**ask, "prompt": q})[0]}), name=n)
        for n, q in (("B", "Zebra runtime"), ("A", "zebra tuning"))
    }
    run["Zebra runtime"].start()
    assert inside.wait(5)
    run["zebra tuning"].start()
    run["zebra tuning"].join(0.5)
    go.set()
    for t in run.values():
        t.join(10)
    assert "PYTHONUTF8=1" in out["B"]  # as main shows it to B, which read the state before A
    assert any(m[0] in "!~" for m in read["A"][0])  # A read the state after B wrote what it showed


def test_unreadable_or_unwritable_session_state_still_gives_recall(home, capsys):
    import stat

    from mememo import hook

    if os.name != "nt" and os.geteuid() == 0:
        pytest.skip("root writes a read-only file")
    zebra_runtime()
    path = hook._seen_file("s1")
    os.makedirs(os.path.dirname(path))
    with open(path, "wb") as f:
        f.write(b"\x81\x8d\x8f\x90\x9d\xff\xfe")
    ask = {"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"}
    assert "runtime detail 0" in hook._prompt(ask)[0]  # bytes no codec reads
    os.remove(path)
    with open(path, "w"):
        pass
    os.chmod(path, stat.S_IREAD)
    try:
        assert "runtime detail 0" in hook._prompt(ask)[0]
        assert "session write" in capsys.readouterr().err
    finally:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    assert "runtime detail 0" in hook._prompt(ask)[0]  # not marked when the write failed: it is not lost
    assert hook._prompt(ask) == ("", 0)
    os.remove(path)
    assert "runtime detail 0" in hook._prompt(ask)[0]  # a missing file is an empty session


def test_a_session_file_with_a_bad_byte_is_read_as_empty(home, capsys):
    from mememo import hook

    zebra_runtime()
    (sha,) = swept().execute("select sha from chunks where claim like 'Zebra tuning runtime%'").fetchone()
    path = hook._seen_file("s1")
    os.makedirs(os.path.dirname(path))
    with open(path, "wb") as f:
        f.write(b"!" + sha[:9].encode() + b"\xff" + sha[9:].encode() + b"\n")  # dropping the byte gives a real mark
    assert "PYTHONUTF8=1" in hook._prompt({"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"})[0]
    assert "session read" in capsys.readouterr().err


def held(path):
    """A thread that holds path's lock until the returned event is set."""
    import threading

    inside, done = threading.Event(), threading.Event()

    def hold():
        with store._locked(path):
            inside.set()
            done.wait(20)

    threading.Thread(target=hold, daemon=True).start()
    assert inside.wait(5)
    return done


def test_a_lock_waits_for_a_live_holder_and_is_freed_when_one_dies(home):
    import subprocess

    p = str(home / "f")
    done = held(p)
    with pytest.raises(TimeoutError):  # about 2 s: it waits, it does not walk in
        with store._locked(p):
            pass
    done.set()
    with store._locked(p, wait=5):
        pass
    code = (
        f"import os, sys; sys.path.insert(0, {SRC!r}); from mememo import store; store._locked({p!r}).__enter__();"
        " print('held', flush=True); os._exit(1)"
    )
    assert "held" in subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout
    with store._locked(p, wait=0):  # the OS freed the dead holder's lock: no stale wait
        pass
    with open(p + ".lock", "wb") as f:
        f.write(b"999999 a token an older build left")
    with store._locked(p, wait=0):
        pass


def test_a_busy_answer_from_the_os_lock_is_waited_out(home, monkeypatch):
    import errno

    mod, name = (store.msvcrt, "locking") if os.name == "nt" else (store.fcntl, "flock")
    real, calls = getattr(mod, name), []

    def once(*a):
        calls.append(a)
        if len(calls) == 1:
            raise PermissionError(errno.EACCES, "held by another")
        return real(*a)

    monkeypatch.setattr(mod, name, once)
    with store._locked(str(home / "f")):
        pass
    assert len(calls) >= 2


def test_a_prompt_that_cannot_lock_its_session_gives_recall_and_marks_nothing(home):
    from mememo import hook

    zebra_runtime()
    path = hook._seen_file("s1")
    os.makedirs(os.path.dirname(path))
    done = held(path)
    ask = {"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"}
    assert "PYTHONUTF8=1" in hook._prompt(ask)[0]
    assert not os.path.exists(path)
    done.set()
    assert "PYTHONUTF8=1" in hook._prompt(ask)[0]


def delayed_prompt(monkeypatch, ask, during):
    """Run a prompt that stops right after reading the session state, call during(), then let it write."""
    import threading

    from mememo import hook

    real, inside, go = hook._marks, threading.Event(), threading.Event()

    def paused(*a):
        marks = real(*a)
        if threading.current_thread().name == "B":
            inside.set()
            go.wait(10)
        return marks

    monkeypatch.setattr(hook, "_marks", paused)
    out = []
    b = threading.Thread(target=lambda: out.append(hook._prompt(ask)), name="B")
    b.start()
    assert inside.wait(5)
    during()
    go.set()
    b.join(10)
    monkeypatch.setattr(hook, "_marks", real)
    assert out  # B ran to the end


def test_a_clear_while_a_prompt_holds_the_session_voids_what_it_writes(home, monkeypatch):
    from mememo import hook

    zebra_runtime()
    ask = {"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"}
    path = hook._seen_file("s1")
    gens = []
    delayed_prompt(monkeypatch, ask, lambda: gens.append(hook._forget(path)))  # no lock: it does not wait
    assert hook._generation(path) == gens[-1] and "0:!" in open(path).read()  # B wrote, under the old generation
    assert "PYTHONUTF8=1" in hook._prompt(ask)[0]
    assert hook._prompt(ask) == ("", 0)
    assert hook._prompt(ask)[1] == 0
    delayed_prompt(monkeypatch, ask, lambda: gens.extend((hook._forget(path), hook._forget(path))))  # two clears
    assert hook._generation(path) == gens[-1] > gens[-2] > gens[-3]
    assert "PYTHONUTF8=1" in hook._prompt(ask)[0] and hook._prompt(ask) == ("", 0)
    assert all(m.startswith(f"{gens[-1]}:") for m in open(path).read().split())  # older generations written over
    assert os.listdir(path + ".clears") == [str(gens[-1])]  # pruned to the newest
    hook._forget(path)
    assert "PYTHONUTF8=1" in hook._prompt(ask)[0]  # clears in a row each count


def test_a_clear_id_is_never_used_again(home, monkeypatch):
    from mememo import hook

    zebra_runtime()
    ask = {"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"}
    path = hook._seen_file("s1")
    hook._forget(path), hook._forget(path)
    assert "PYTHONUTF8=1" in hook._prompt(ask)[0] and hook._prompt(ask) == ("", 0)
    newest = hook._generation(path)
    os.remove(os.path.join(path + ".clears", str(newest)))  # by hand: what is left is no generation marks were in
    assert "PYTHONUTF8=1" in hook._prompt(ask)[0]
    hook._forget(path)
    assert hook._generation(path) > newest and "PYTHONUTF8=1" in hook._prompt(ask)[0]
    monkeypatch.setattr(hook.time, "time_ns", lambda: 5)  # a clock that stands still or steps back
    assert hook._forget(path) == hook._generation(path) > newest


def test_a_clear_that_picked_its_id_first_but_made_it_last_comes_after(home, monkeypatch):
    from mememo import hook

    path = hook._seen_file("s1")
    os.makedirs(path + ".clears")
    real = os.open

    def late(p, *a):  # another clear makes a larger id between this one picking its id and making it
        if p.endswith(os.sep + "100"):
            os.close(real(os.path.join(path + ".clears", "200"), *a))
        return real(p, *a)

    monkeypatch.setattr(hook.time, "time_ns", lambda: 100)
    monkeypatch.setattr(os, "open", late)
    assert hook._forget(path) == 201 and hook._generation(path) == 201
    monkeypatch.setattr(os, "open", real)
    os.close(real(os.path.join(path + ".clears", "202"), os.O_CREAT | os.O_WRONLY))
    monkeypatch.setattr(hook.time, "time_ns", lambda: 202)
    assert hook._forget(path) == 203  # a taken id moves on


def test_pruning_never_drops_the_newest_clear(home):
    import threading

    from mememo import hook

    zebra_runtime()
    ask = {"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"}
    path = hook._seen_file("s1")
    gens = []
    clears = threading.Thread(target=lambda: [gens.append(hook._forget(path)) for _ in range(40)])
    clears.start()
    while clears.is_alive():
        hook._prompt(ask)
    clears.join()
    assert None not in gens and gens == sorted(set(gens)) and hook._generation(path) == gens[-1]
    hook._prompt(ask)
    assert os.listdir(path + ".clears") == [str(gens[-1])]


def test_a_generation_that_cannot_be_read_still_gives_recall_and_writes_nothing(home, monkeypatch):
    from mememo import hook

    zebra_runtime()
    ask = {"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"}
    path = hook._seen_file("s1")
    assert hook._prompt(ask)[1]
    hook._forget(path)
    before = open(path, "rb").read()
    real = os.listdir

    def denied(d):
        if str(d).endswith(".clears"):
            raise PermissionError(13, "denied", d)
        return real(d)

    monkeypatch.setattr(os, "listdir", denied)
    assert "PYTHONUTF8=1" in hook._prompt(ask)[0] and "PYTHONUTF8=1" in hook._prompt(ask)[0]
    assert open(path, "rb").read() == before and hook._forget(path) is None


def test_a_clear_on_a_session_that_never_recalled_makes_one_file(home):
    from mememo import hook

    hook._session_start({"cwd": str(home), "session_id": "s9", "source": "clear"})
    path = hook._seen_file("s9")
    assert os.listdir(os.path.dirname(path)) == ["s9.txt.clears"] and len(os.listdir(path + ".clears")) == 1


def test_a_note_file_that_is_gone_gets_no_lock_file(home):
    cid, path = store.add_card("global", "x", "project", "Kiwi deploys on Fridays", "")
    with pytest.raises(ValueError):
        store.link_supersedes(path + ".gone.md", cid, ["m-x"])
    assert not os.path.exists(path + ".gone.md" + store.KLOCK) and os.path.exists(path + store.KLOCK)


def test_a_filesystem_without_locks_still_takes_the_write(home, monkeypatch, capsys):
    import errno

    def none(fd):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(store, "_grab", none)
    _, path = store.add_card("global", "x", "project", "Kiwi deploys on Fridays", "")
    assert "Kiwi deploys" in open(path, encoding="utf-8").read() and "no file locks" in capsys.readouterr().err


def test_a_bad_byte_is_written_over(home):
    from mememo import hook

    zebra_runtime()
    path = hook._seen_file("s1")
    os.makedirs(os.path.dirname(path))
    with open(path, "wb") as f:
        f.write(b"\xff\n")
    ask = {"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"}
    assert hook._prompt(ask)[1] and hook._prompt(ask) == ("", 0)  # the next prompt reads the marks again


def test_a_clear_whose_file_is_removed_by_hand_still_forgets_what_was_shown(home):
    from mememo import hook

    zebra_runtime()
    ask = {"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"}
    path = hook._seen_file("s1")
    assert hook._prompt(ask)[1] and hook._prompt(ask) == ("", 0)
    hook._forget(path)
    for name in os.listdir(path + ".clears"):
        os.remove(os.path.join(path + ".clears", name))  # generation 0 again: its marks must be gone too
    assert "PYTHONUTF8=1" in hook._prompt(ask)[0]


def test_a_session_file_with_text_beyond_the_ansi_code_page_is_written_over_as_utf8(home):
    from mememo import hook  # fails only where the default encoding is not UTF-8, as on Windows

    zebra_runtime()
    path = hook._seen_file("s1")
    gen = hook._forget(path)
    with open(path, "wb") as f:
        f.write(f"{gen}:\U0001f600\n0:old\n".encode())
    ask = {"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"}
    assert hook._prompt(ask)[1] and hook._prompt(ask) == ("", 0)
    assert f"{gen}:\U0001f600" in open(path, encoding="utf-8").read()


def test_a_torn_last_mark_is_written_over(home):
    from mememo import hook

    zebra_runtime()
    path = hook._seen_file("s1")
    os.makedirs(os.path.dirname(path))
    with open(path, "wb") as f:
        f.write(b"0:!abc")
    ask = {"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"}
    assert hook._prompt(ask)[1] and hook._prompt(ask) == ("", 0)
    words = open(path, encoding="utf-8").read().split()  # not "abc" in the text: a hash may hold it
    assert "0:!abc" not in words and all(re.fullmatch(r"\d+:[!~]?[^:]+", w) for w in words)  # none glued on


def test_clear_forgets_what_the_session_was_shown(home):
    from mememo import hook

    zebra_runtime()
    ask = {"cwd": str(home), "session_id": "s1", "prompt": "Zebra runtime"}
    assert hook._prompt(ask)[1] and hook._prompt(ask) == ("", 0)
    hook._session_start({"cwd": str(home), "session_id": "s1", "source": "resume"})
    assert hook._prompt(ask) == ("", 0)
    hook._session_start({"cwd": str(home), "session_id": "s1", "source": "clear"})
    assert "runtime detail 0" in hook._prompt(ask)[0]


def test_a_body_that_swaps_the_claims_words_is_not_bare():
    assert not index._bare("Heron Worker calls Heron API", "Heron API calls Heron Worker.")
    assert index._bare("Heron Worker calls Heron API", "Heron Worker calls Heron API.")
    assert not index._bare("Heron Worker calls Heron API", 'The user said on 2026-01-01: "Worker calls Heron API"')
    claim = "Zebra listens on port 5433"
    assert index._bare(claim, f'The user said on 2026-01-01: "{claim}"\n{claim}.')  # a quote, then restated
    assert index._bare("Heron Worker calls Heron API", "Heron Worker. Heron Worker calls Heron API.")
    assert not index._bare(claim, f"{claim}. Port 5433.")  # a piece is the claim or its start
    assert not index._bare("Zebra port is 9000 and Heron port is 5433", "Zebra port is 5433")
    assert not index._bare(claim, 'The user said on 2026-01-01: "Zebra on port 5433"')  # each sentence one run
    two = "Zebra port is 9000 and Heron port is 5433"
    for body in ("Zebra port is: 5433", "Zebra port is\n5433", "Zebra: 5433. Heron: 9000."):
        assert not index._bare(two, body)
    assert not index._bare("Staging is eu-west-1; prod is us-east-1", "Staging: us-east-1\nProd: eu-west-1")
    assert index._bare(claim, "Zebra listens\non port 5433")  # a wrapped line goes on with its run
    for body in ("Zebra port? 5433. Heron port? 9000.", "Zebra port is... 5433", "Zebra port is.\n5433"):
        assert not index._bare(two, body)
    assert not index._bare("Staging is eu-west-1; prod is us-east-1", "Staging? us-east-1. Prod? eu-west-1.")
    assert not index._bare("Owner is Dana. Backup owner is Lee", "Owner is Lee")
    for multi in ("Staging is eu-west-1; prod is us-east-1", "Owner is Dana. Backup owner is Lee"):
        assert index._bare(multi, multi) and index._bare(multi, f'The user said on 2026-01-01: "{multi}"')


def test_a_near_miss_is_told_by_whole_word_forms_only(monkeypatch):
    names = {("heron", "analytics"): True}
    con = swept()
    monkeypatch.setattr(search, "_names", lambda *a, **k: names)  # the probe needs no notes here
    _, look = search._naming(
        con, "What string does Heron Analytics use?", ["string", "heron", "analytics"], False, "fts"
    )
    assert look({"lane": "global", "claim": "Heron Analytics streams logs", "body": "", "keys": "", "cos": 0.4})[1]
    _, look = search._naming(con, "Who owns Heron Analytics?", ["owns", "heron", "analytics"], False, "fts")
    assert not look(
        {"lane": "global", "claim": "Heron Analytics is owned by Dana", "body": "", "keys": "", "cos": 0.4}
    )[1]


def test_a_note_with_the_asked_word_in_another_form_is_no_near_miss(monkeypatch):
    card("global/h.md", "m-a1", "2026-11-02", "Heron Analytics is the reporting product, owned by Dana")
    card("global/h.md", "m-a2", "2026-11-01", "Heron Analytics runs on PostgreSQL 15")
    con = swept()
    monkeypatch.setattr(vectors, "lookup", lambda _q: [(s, 0.45) for (s,) in con.execute("select sha from chunks")])
    assert "m-a1" in [h["card_id"] for h in search.search(con, "Who owns Heron Analytics?", unknown=True)]


def test_the_session_protocol_is_no_longer_than_mains():
    # main lists no fewer notes; 2.6 adds the pin and searched-only-when-run lines (197 chars)
    assert len(search.PROTOCOL) <= 1526 and search.PROTOCOL.count("{cmd}") <= 4


def test_keys_come_back_when_another_build_indexed_the_file_without_them():
    card("global/a.md", "m-a1", "2026-01-01", "Uses Prisma 5 as its ORM", extra=" | keys: heron analytics, orm")
    con = swept()
    con.execute("update chunks set keys=null")  # what origin/main's sweep of the file leaves
    index.sweep(con)
    assert con.execute("select keys from chunks where current=1").fetchone()[0] == "heron analytics, orm"
    assert con.execute("select count(*) from fts_k where fts_k match 'keys:analytics'").fetchone()[0] == 1


def test_keys_stay_indexed_when_another_build_rewrites_the_chunks():
    card("global/a.md", "m-a1", "2026-01-01", "Uses Prisma 5 as its ORM", extra=" | keys: heron analytics, orm")
    con = swept()
    con.executescript(  # what origin/main's rebuild does: fts by hand, chunks emptied and refilled
        "insert into fts(fts) values('delete-all'); delete from chunks;"
        "insert into chunks(sha, path, lane, type, card_id, date, claim, body) values('x', 'global/b.md', 'global',"
        " 'project', 'm-b1', '2026-01-02', 'Zebra listens on port 5433', 'noted');"
        "insert into fts(rowid, claim, body) select id, claim, body from chunks;"
    )
    assert con.execute("select count(*) from fts_k where fts_k match 'prisma'").fetchone()[0] == 0
    assert con.execute("select count(*) from fts_k where fts_k match 'zebra'").fetchone()[0] == 1


def test_add_lists_an_older_version_whose_claim_capitalizes_the_subject(capsys):
    cli.main(["add", "--claim", "Heron Analytics ORM is Prisma", "--topic", "ha"])
    cli.main(["add", "--claim", "The Heron Analytics ORM is Drizzle", "--topic", "ha2"])
    assert "Heron Analytics ORM is Prisma" in capsys.readouterr().out.split("possible older")[-1]


def test_a_read_only_index_from_before_keys_still_recalls(home):
    import stat

    from mememo import hook

    db = os.path.join(home, "index.db")
    con = sqlite3.connect(db)
    con.executescript(
        "create table chunks(id integer primary key, sha text unique, path text, lane text, type text, card_id text,"
        " supersedes text, date text, src text, claim text, body text, current int default 1,"
        " superseded int default 0, first_seen real, last_seen real);"
        "create virtual table fts using fts5(claim, body, content='chunks', content_rowid='id');"
        "insert into chunks(id, sha, path, lane, type, card_id, date, claim, body) values(1, 's', 'global/a.md',"
        " 'global', 'project', 'm-a1', '2026-01-01', 'zebra deploy key rotates monthly', 'noted');"
        "insert into fts(rowid, claim, body) values(1, 'zebra deploy key rotates monthly', 'noted');"
    )
    con.close()
    os.chmod(db, stat.S_IREAD)
    try:
        text, n = hook._prompt({"cwd": str(home), "prompt": "zebra deploy key rotates"})
    finally:
        os.chmod(db, stat.S_IREAD | stat.S_IWRITE)
    assert n == 1 and "rotates monthly" in text


def test_the_newest_state_answer_keeps_a_slot_beside_older_subject_notes_of_its_file():
    card("global/p.md", "m-a1", "2025-03-01", "Pelican CRM staging database moved to port 7000")
    card("global/p.md", "m-a2", "2025-04-01", "Pelican CRM staging cache moved to Redis 7")
    card("global/p.md", "m-a3", "2026-11-01", "Pelican CRM v3.2 released")
    hits = search.search(swept(), "What is the current Pelican CRM version on staging?", k=20, semantic=False)
    assert "m-a3" in [h["card_id"] for h in hits]


def test_a_fact_inside_a_captured_quote_is_not_bare():
    claim = "Zebra listens on port 5433"
    assert index._bare(claim, "") and index._bare(claim, f"{claim}.")
    assert not index._bare(claim, 'The user said on 2026-01-01: "port 5433"')  # the claim or its start only
    assert not index._bare(claim, 'The user said on 2026-01-01: "Zebra listens on port 5433; admin port is 9000"')
    assert not index._bare("X", 'The agent reported on 2026-12-01: "x" and then "b c d"')
    assert not index._bare("Zebra data directory is /srv/zebra-data", 'The user said on 2026-01-01: "/srv/zebra/data"')
    assert not index._bare("Zebra data directory is /srv/zebra/data", 'The user said on 2026-01-01: "/srv/Zebra/data"')
    assert index._bare("Don't deploy zebra on Fridays", 'The user said on 2026-01-01: "don\'t deploy zebra on Fridays"')
    assert index._bare("Zebra data directory is /srv/zebra/data", 'The user said on 2026-01-01: "zebra data directory"')
    assert index._bare(claim, 'The user said on 2026-01-01: "Zebra listens on port 5433."\r\n')
    assert not index._bare("Zebra does not listen on port 5433", "Zebra does listen on port 5433")
    assert not index._bare("Zebra listens on port 5433", "Zebra doesn't listen on port 5433")


def test_slot_keeps_a_repeated_key_and_folds_case():
    assert store.slot("a, a, b") == ("a", "a")
    assert store.slot("CAFÉ GRÖSSE, Port") == store.slot("café größe, port") == ("café grösse", "port")
    assert store.clean_keys(f"a, b, {'x' * 250}, c") == "a, b, c" and not store.slot(f"{'x' * 250}, a, b")


def test_the_digest_lists_all_notes_only_when_no_file_was_cut():
    card("global/a.md", "m-a1", "2026-01-01", "short older note")
    card("global/a.md", "m-a2", "2026-01-02", "second note in a")
    card("global/z.md", "m-a3", "2025-01-01", "L" * 300)
    con = swept()
    for budget in range(2000, 4000, 7):
        text = search.digest(con, "global", budget=budget)
        assert not ("more files" in text and "All other live notes" in text), budget


def test_state_question_without_a_subject_uses_the_lane():
    card("repos/o/rocket/s.md", "m-a1", "2026-03-01", "rocket v0.4.0 released")
    card("repos/o/rocket/s.md", "m-a2", "2026-06-01", "rocket v0.6.0 merged")
    card("repos/o/plane/s.md", "m-a3", "2026-07-01", "plane v9 merged")
    con = swept()
    hits = search.search(con, "where did we stop?", "repos/o/rocket")
    assert "v0.6.0" in hits[0]["claim"] and not any("plane" in h["claim"] for h in hits)
    assert search.search(con, "where did we stop?") == []


def test_old_unique_fact_is_not_buried_by_recent_notes():
    card("global/old.md", "m-a1", "2024-01-01", "The zebra cluster needs kernel flag nohz")
    for i in range(8):
        card("global/new.md", f"m-b{i}", "2026-06-01", f"The cluster upgrade step {i} is done")
    assert "nohz" in search.search(swept(), "zebra cluster kernel flag")[0]["claim"]


def test_prose_date_comes_from_its_text_not_a_fresh_checkout():
    write("global/p.md", "---\ndescription: p\n---\n## Status (2026-02-03)\nzebra plan due 2999-01-01\n\nzebra idea\n")
    con = swept()
    assert {r[0] for r in con.execute("select date from chunks")} == {"2026-02-03"}


def test_supersedes_accepts_a_file_and_several_cards():
    write("global/legacy.md", "---\ndescription: legacy\n---\n2026-01-01: zebra host is alpha\n")
    card("global/z.md", "m-a1", "2026-02-01", "zebra host is beta", supersedes="global/legacy.md")
    card("global/z2.md", "m-b1", "2026-02-01", "zebra host moved once")
    card("global/z2.md", "m-b2", "2026-02-02", "zebra host is gamma", supersedes="m-b1, m-a1")
    card("global/z2.md", "m-b3", "2026-02-03", "zebra host is delta")
    claims = {h["claim"] for h in search.search(swept(), "zebra host")}
    assert claims == {"zebra host is gamma", "zebra host is delta"}


def test_digest_shows_live_claims_only():
    card("global/a.md", "m-a1", "2026-01-01", "rocket push is held")
    card("global/a.md", "m-a2", "2026-01-02", "rocket v2 is released", supersedes="m-a1")
    card("global/b.md", "m-b1", "2026-01-01", "plane review is pending")
    card("global/c.md", "m-c1", "2026-01-03", "plane review is done", supersedes="m-b1")
    text = search.digest(swept(), "global")
    assert "rocket v2 is released" in text and "plane review is done" in text
    assert "push is held" not in text and "review is pending" not in text


def test_repeated_state_question_does_not_fall_back_to_older_notes(home):
    env = {**os.environ, "MEMEMO_HOME": str(home)}
    card("global/r.md", "m-a1", "2026-06-01", "rocket v0.4.0 released")
    card("global/r2.md", "m-a2", "2026-06-02", "rocket v0.6.0 released")
    swept().close()
    ask = {
        "hook_event_name": "UserPromptSubmit",
        "prompt": "rocket current version",
        "session_id": "s",
        "cwd": str(home),
    }
    for _ in range(2):
        assert "v0.6.0" in run_hook(ask, env)["hookSpecificOutput"]["additionalContext"]


def test_add_rejects_unknown_supersedes_and_supersede_links_later(capsys):
    with pytest.raises(SystemExit):
        cli.main(["add", "--claim", "rocket v2 released", "--supersedes", "m-nope"])
    cli.main(["add", "--claim", "rocket gateway v1 released to production"])
    old = capsys.readouterr().out.split()[1]
    cli.main(["add", "--claim", "rocket gateway v2 released to production", "--topic", "later"])
    out = capsys.readouterr().out
    new = out.split()[1]
    assert old in out  # named as a possible older version
    cli.main(["supersede", new, old])
    assert [h["card_id"] for h in search.search(index.connect(), "rocket gateway production")] == [new]


def test_upgrade_reindexes_without_losing_old_chunks():
    old, _ = store.add_card("global", "db", "project", "zebra db is on port 1", "said")
    write("global/gone.md", "---\ndescription: gone\n---\nThe zebra key rotates monthly.\n")
    con = swept()
    os.remove(os.path.join(store.mem_root(), "global", "gone.md"))
    index.sweep(con)
    con.execute("pragma user_version=0")
    con.execute("update chunks set superseded=1")
    index.sweep(con)
    assert search.search(con, "zebra db port")[0]["card_id"] == old
    assert search.search(con, "zebra key rotates monthly", include_old=True)


def test_next_day_note_beats_a_better_worded_one():
    card("global/r1.md", "m-a1", "2026-06-01", "rocket rocket release", "rocket release rocket release")
    card(
        "global/r2.md", "m-a2", "2026-06-02", "rocket 0.6.3 merged; field test on the other machine is ok", "long " * 80
    )
    assert "0.6.3" in search.search(swept(), "latest rocket release")[0]["claim"]


def test_passing_mention_and_detailed_question_are_not_state():
    card("global/rocket.md", "m-a1", "2025-01-01", "rocket 1.2 released")
    card("global/plane.md", "m-b1", "2026-06-01", "plane dev load works", "same trick as rocket")
    con = swept()
    assert "rocket 1.2" in search.search(con, "rocket latest version")[0]["claim"]
    assert not search.is_state("why does the current parser walker drop nested generic edges in rocket")


def superseded(con, path):
    return [
        r[0]
        for r in con.execute("select superseded from chunks where path=? and card_id is null and current=1", (path,))
    ]


def test_replaced_prose_stays_replaced_after_later_edits():
    write("global/legacy.md", "---\ndescription: legacy\n---\nzebra host is alpha\n")
    card("global/legacy.md", "m-a1", "2026-02-03", "zebra host is beta", supersedes="global/legacy.md")
    write("global/due.md", "---\ndescription: due\n---\n2026-01-02: zebra host alpha, due 2026-01-28\n")
    card("global/x.md", "m-a2", "2026-01-08", "zebra host gamma", supersedes="global/due.md")
    con = swept()
    card("global/legacy.md", "m-a3", "2026-02-07", "unrelated giraffe note")
    os.utime(os.path.join(store.mem_root(), "global", "due.md"))
    index.sweep(con)
    assert superseded(con, "global/legacy.md") == [1] and superseded(con, "global/due.md") == [1]


def test_undated_prose_is_never_the_latest():
    write("global/rocket-plan.md", "---\ndescription: rocket plan\n---\nrocket version idea\n")
    card("global/rocket.md", "m-a1", "2025-01-01", "rocket 1.2 released")
    hits = search.search(swept(), "rocket latest version")
    assert "1.2" in hits[0]["claim"] and "undated" in search.recall_block(hits)


def test_supersede_refuses_a_cycle_and_can_be_undone():
    card("global/z.md", "m-a1", "2026-01-01", "zebra host is alpha")
    card("global/z.md", "m-a2", "2026-01-02", "zebra host is beta")
    cli.main(["supersede", "m-a1", "m-a2"])
    with pytest.raises(SystemExit):
        cli.main(["supersede", "m-a2", "m-a1"])
    cli.main(["supersede", "--undo", "m-a1", "m-a2"])
    cli.main(["supersede", "m-a2", "m-a1"])
    assert [h["card_id"] for h in search.search(index.connect(), "zebra host")] == ["m-a2"]


def test_supersede_handles_a_path_with_spaces():
    write("global/my notes.md", "---\ndescription: n\n---\nzebra host is alpha\n")
    card("global/z.md", "m-a1", "2026-01-01", "zebra host is beta")
    cli.main(["supersede", "m-a1", "global/my notes.md"])
    assert superseded(index.connect(), "global/my notes.md") == [1]


def test_add_lists_old_versions_for_state_worded_claims(capsys):
    card("global/r.md", "m-a1", "2025-01-01", "rocket version 1.0 is deployed to production")
    cli.main(["add", "--claim", "rocket version 2.0 is deployed to production", "--topic", "other"])
    assert "m-a1" in capsys.readouterr().out


def test_newest_note_survives_a_much_better_worded_older_one():
    card("global/a.md", "m-a1", "2026-06-01", "rocket rocket 0.5 release rocket", "rocket " * 20)
    card("global/rocket.md", "m-a2", "2026-06-04", "0.6 merged and tagged", "filler words here " * 60 + "rocket")
    assert "0.6" in search.search(swept(), "rocket latest version")[0]["claim"]


def test_rules_survive_state_wording():
    card("global/py.md", "m-a1", "2025-01-01", "Always use Python version 3.10 for new projects", type_="feedback")
    for i in range(8):
        card(f"global/b{i}.md", f"m-b{i}", "2026-06-01", f"python bench script {i} moved to tools")
    assert any(h["card_id"] == "m-a1" for h in search.search(swept(), "which python version should I use"))


def test_same_day_notes_order_by_creation_time():
    old, _ = store.add_card("global", "rocket", "project", "rocket v1.0 released", "")
    store.add_card("global", "other", "project", "giraffe", "")
    store.add_card(
        "global", "rocket", "project", "rocket v1.1 released after the hotfix for login was merged", "long " * 50
    )
    con = swept()
    cli.main(["supersede", old, con.execute("select card_id from chunks where claim='giraffe'").fetchone()[0]])
    assert "v1.1" in search.search(con, "rocket latest version")[0]["claim"]
    index_part = search.digest(con, "global").split("All other live notes")[0]
    assert "v1.1" in index_part and "v1.0" not in index_part


def test_small_memory_digest_lists_every_live_note_but_not_replaced_ones():
    card("global/db.md", "m-a1", "2026-01-01", "pelican runs PostgreSQL 14")
    card("global/db.md", "m-a2", "2026-01-02", "pelican listens on port 6432")
    card("global/up.md", "m-a3", "2026-02-01", "pelican runs PostgreSQL 16", supersedes="m-a1")
    text = search.digest(swept(), "global")
    assert "port 6432" in text and "PostgreSQL 16" in text and "PostgreSQL 14" not in text
    assert "All other live notes" not in search.digest(swept(), "global", budget=len(text) - 200)


def test_add_with_supersedes_saves_even_if_the_index_is_broken(home):
    (home / "index.db").write_bytes(b"not a database" * 100)
    cli.main(["add", "--claim", "zebra new", "--topic", "z", "--supersedes", "m-a1"])
    assert "zebra new" in (home / "memory" / "global" / "z.md").read_text()


def test_version_matches_pyproject():
    with open(os.path.join(SRC, "..", "pyproject.toml"), encoding="utf-8") as f:
        assert f'version = "{cli.__version__}"' in f.read()


def claims(prompt, **kw):
    return [h["claim"] for h in search.search(swept(), prompt, **kw)]


def test_path_ref_replaces_prose_but_never_cards():
    write("global/notes.md", "zebra gateway is on alpha\n")
    card("global/notes.md", "m-b1", "2026-01-01", "giraffe backup key is in vault")
    card("global/z.md", "m-a1", "2026-02-01", "zebra gateway is on beta", supersedes="global/notes.md")
    assert claims("zebra gateway") == ["zebra gateway is on beta"]
    assert claims("giraffe backup vault") == ["giraffe backup key is in vault"]
    cli.main(["supersede", "m-b1", "m-a1"])
    assert "giraffe backup key is in vault" in claims("giraffe backup vault")


def test_supersede_reports_what_it_hid_and_undo_needs_a_link(capsys):
    write("global/p.md", "2026-03-01 zebra host is gamma\n")
    card("global/z.md", "m-a1", "2026-02-01", "zebra host is beta")
    cli.main(["supersede", "m-a1", "global/p.md"])
    assert "0 prose note(s) hidden, 1 dated later" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="global/z.md"):  # only cards in there: name their ids
        cli.main(["supersede", "m-a1", "global/z.md"])
    with pytest.raises(SystemExit, match="m-zzz"):
        cli.main(["supersede", "--undo", "m-a1", "m-zzz"])


def test_where_did_we_leave_off_means_this_project():
    card("repos/o/rocket/r.md", "m-a1", "2026-02-01", "rocket v0.6.0 merged")
    card("global/hr.md", "m-b1", "2026-01-01", "annual leave is 20 days")
    for q in (
        "where did we leave off?",
        "what is the current state of this project",
        "what's the latest version of this repo",
        "continue where we left off",
    ):
        assert claims(q, lane="repos/o/rocket") == ["rocket v0.6.0 merged"], q


def test_state_question_keeps_notes_that_match_only_in_the_body():
    card("global/net.md", "m-a1", "2026-02-01", "network layout", "zebra listens on port 1234")
    card("global/harbor.md", "m-b1", "2026-02-02", "harbor port fees")
    assert "network layout" in claims("zebra port status")
    card("global/log.md", "m-c1", "2026-02-03", "0.6 merged and tagged", "rocket build is out")
    card("global/rule.md", "m-d1", "2026-01-01", "rocket: never push friday", type_="feedback")
    assert claims("rocket latest version") == ["0.6 merged and tagged", "rocket: never push friday"]
    assert claims("rocket latest version", k=1) == ["0.6 merged and tagged"]


def test_generic_state_question_keeps_this_projects_note_in_view():
    card("repos/o/rocket/c.md", "m-a0", "2026-06-01", "rocket CI is green on main")
    for i in range(7):
        card(f"repos/o/other{i}/c.md", f"m-b{i}", "2026-06-02", f"other{i} CI is red")
    assert "rocket CI is green on main" in claims("CI status", lane="repos/o/rocket")[:3]


def test_bad_card_date_and_running_logs_are_dated_correctly():
    card("global/a.md", "m-a1", "June 2025", "rocket 0.1 shipped")
    write("global/rocket.md", "- 2026-01-01: rocket 0.2 shipped\n- 2026-06-01: rocket 0.6 shipped\n")
    card("global/c.md", "m-c1", "2026-03-01", "rocket 0.3 shipped")
    hits = search.search(swept(), "rocket latest version")
    assert [h["path"] for h in hits] == ["global/rocket.md", "global/c.md", "global/a.md"]


def dates(con, path):
    return [r[0] for r in con.execute("select date from chunks where path=? and current=1 order by id", (path,))]


def test_dates_from_logs_under_headings_timestamps_and_utc_days():
    write("global/rocket.md", "## Log (started 2026-01-01)\n- 2026-02-01: rocket 0.2\n- 2026-06-01: rocket 0.6\n")
    card("global/t.md", "m-a1", "2026-06-01T10:30", "rocket built", "replaces build of 2025-01-01")
    write("global/utc.md", "2026-12-09: rocket shipped\n")
    write("global/later.md", "rocket plan, due 2026-12-20\n")
    day = time.mktime((2026, 12, 8, 20, 0, 0, 0, 0, -1))
    for n in ("utc.md", "later.md"):
        os.utime(os.path.join(store.mem_root(), "global", n), (day, day))
    con = swept()
    assert dates(con, "global/rocket.md") == ["2026-06-01"] and dates(con, "global/t.md") == ["2026-06-01"]
    assert dates(con, "global/utc.md") == ["2026-12-09"] and dates(con, "global/later.md") == [None]


def test_upgrade_redates_deleted_prose():
    write("global/gone.md", "zebra key rotates\n")
    con = swept()
    os.remove(os.path.join(store.mem_root(), "global", "gone.md"))
    index.sweep(con)
    con.execute("update chunks set date='2026-12-01'")  # 2.0.0 stored the file time
    con.execute("pragma user_version=0")
    index.sweep(con)
    index.restore_snapshot("global/gone.md")
    index.sweep(con)
    assert dates(con, "global/gone.md") == [None]


def test_this_projects_body_match_is_not_dropped_for_another_project():
    card("repos/o/foo/a.md", "m-a1", "2026-06-05", "pipeline now green", "CI passes on main")
    card("repos/o/bar/b.md", "m-b1", "2026-01-01", "bar CI red")
    assert "pipeline now green" in claims("CI status", lane="repos/o/foo")


def test_where_did_we_store_is_not_a_state_question():
    for q in ("where did we store signing keys", "where are we storing the keys"):
        assert not search.is_state(q), q
    for q in ("where did we stop", "where are we with rocket", "where are we?", "where did we leave off on rocket"):
        assert search.is_state(q), q


def test_rule_body_is_shown_for_state_wording():
    card("global/py.md", "m-a1", "2025-01-01", "python version rule", "USE 3.10 EXACTLY", type_="feedback")
    for i in range(5):
        card(f"global/b{i}.md", f"m-b{i}", "2026-06-01", f"python bench {i} moved")
    assert "USE 3.10 EXACTLY" in search.recall_block(search.search(swept(), "which python version should I use"))


def test_later_card_wins_the_day_whatever_its_file():
    store.add_card("global", "rocket", "project", "rocket 1.0 released", "")
    store.add_card("global", "notes", "project", "rocket 1.1 released", "")
    assert claims("rocket latest version")[0] == "rocket 1.1 released"


def test_digest_keeps_the_description_when_prose_is_newer():
    write("global/d.md", "---\ndescription: full deploy runbook\n---\n2026-06-01 deploy steps\n")
    card("global/d.md", "m-a1", "2026-01-01", "old vpn name")
    write("global/e.md", "---\ndescription: soon empty\n---\ntext\n")
    con = swept()
    write("global/e.md", "---\ndescription: soon empty\n---\n")
    index.sweep(con)
    text = search.digest(con, "global")
    assert "global/d.md: full deploy runbook" in text and "soon empty" in text


def test_supersede_edits_the_card_not_a_quote_of_it():
    card("global/o.md", "m-c1", "2026-01-01", "zebra host is alpha")
    card("global/q.md", "m-b1", "2026-01-01", "card format", "example:\nid: m-a1 | date: 2026-01-01")
    card("global/q.md", "m-a1", "2026-02-01", "zebra host is beta")
    cli.main(["supersede", "m-a1", "m-c1"])
    assert claims("zebra host") == ["zebra host is beta"]
    assert claims("zebra host", include_old=True).count("zebra host is beta") == 1


def _secrets():
    a, b = "A" * 20, "a1B2c3D4e5F6g7H8i9J0"
    return [
        "sk-" + "ant-api03-" + b + "-_x",
        "sk-" + "proj-" + b + b,
        "sk-" + b + b,
        "Authorization: Bearer " + b + ".abc-def",
        "AI" + "za" + "Sy" + b + "a1B2c3D4e5F6g7H",
        "sk_" + "live_" + b,
        "sk_" + "test_" + b,
        "npm_" + b + "a1B2c3D4e5F6g7H8",
        "https://deploy:hunter2x@registry.example.com/x",
        "amqp://user:pa55word@broker.example.com",
        "DB_PASS=hunter2",
        "API_TOKEN = 'abc123def456'",
        "password: correct-horse-battery-staple",
        "secret=" + a,
        'client_secret": "s3cr3tv4lue"',
    ]


def test_more_secret_shapes_are_refused_and_redacted():
    for text in _secrets():
        assert store.find_secret(text), text
        assert "[REDACTED]" in store.redact(text), text
        with pytest.raises(ValueError):
            store.add_card("global", "x", "project", "note", text)


def test_ordinary_prose_about_tokens_and_keys_is_left_alone():
    for text in (
        "token: see the README",
        "key: value",
        "password: reset flow",
        "the Bearer token is sent in the header",
        "DB_PASS=${DB_PASS}",
        "password=<your password>",
        "api key: ask ops",
        "secret: v2",
        "tokens: 4096",
        "git@github.com:acme/rocket.git and https://example.com/a/b",
        "ssh://git@host.example/acme/rocket.git",
        "set TOKEN=1 to enable",
        "the sk-learn package",
    ):
        assert store.find_secret(text) is None, text
        assert store.redact(text) == text


@pytest.mark.parametrize(
    "lane", ["..", "repos/../..", "repos/./.", "repos/acme/..", "dirs/..", "global\n", "../global", "repos/a/b/c"]
)
def test_lanes_cannot_climb_out_of_the_memory_folder(lane):
    assert not store.valid_lane(lane)
    with pytest.raises(ValueError):
        store.add_card(lane, "x", "project", "note", "body")
    assert store.valid_lane("repos/acme/rocket.js") and store.valid_lane("dirs/a-b-1") and store.valid_lane("global")


def test_an_origin_of_dots_gets_a_directory_lane(tmp_path):
    repo = tmp_path / "r"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "config").write_text('[remote "origin"]\n\turl = git@host.example:../..\n')
    assert store.lane_for(str(repo)).startswith("dirs/")


def test_secret_scan_stays_fast_on_long_unbroken_text():
    import time

    runs = (
        "a-",
        "a.",
        "a",
        "A_",
        "AB",
        "eyJ",
        "-eyJ",
        "token:",
        "PASS",
        "TOKEN",
        "SECRET_",
        "mysql://a:",
        "://",
        "x:",
        "token ",
        "sk-",
        "password",
        "curl -u ",
        "-----BEGIN PRIVATE KEY-----",
        "Basic ",
        "password='",
    )
    for run in runs:
        t = time.perf_counter()
        store.redact(run * (40000 // len(run)))
        assert time.perf_counter() - t < 1, run


def test_secrets_are_found_and_plain_values_are_not():
    for bad in (
        "postgres://u:p/ss@host/db",
        "https://user:pw12345@host/x",
        "DB_PASS=hunter2hunter2",
        "SECRET_KEY=abc123!xyz",
        "SECRET_KEY_BASE=abc123!xyz",
        "API_TOKEN_PROD=abc123!xyz",
        "API_KEY_2='abc123!xyz'",
        "DB_PWD_OLD=84629175",
        "my_password: hunter22",
        "password: 84629175",
        "client_token = abc123def456",
        "'api_key': 'k3yk3yk3y'",
    ):
        assert store.find_secret(bad), bad
    for fine in (
        "max_token: 128000",
        "MAX_TOKENS=128000",
        'TOKEN_LIMIT="128000"',
        "token: 2026-12-08",
        "token: 12:30",
        "token: see the README",
        "see http://host:80/a",
    ):
        assert not store.find_secret(fine), fine


def test_ids_made_in_one_clock_tick_keep_their_order(monkeypatch):
    now = store.time.time_ns()
    monkeypatch.setattr(store.time, "time_ns", lambda: now)
    made = [store.new_id() for _ in range(50)]
    assert made == sorted(made)


def test_a_url_password_without_a_user_name_is_a_secret():
    for bad in ("redis://:correcthorse7@cache:6379", "https://:password123@host/x", "postgres://:p/ss@host/db"):
        assert store.find_secret(bad), bad


def test_the_newest_of_many_cards_of_one_day_is_not_cut_off():
    for i in range(70):
        store.add_card("repos/o/foo", f"n{i}", "project", f"step {i} finished", "")
    assert claims("what is the status?", lane="repos/o/foo")[0] == "step 69 finished"


def test_more_secret_shapes_are_found():
    for bad in (
        "github_" + "pat_11ABCDEFG0abcdefghijkl_mnopqrstuvwxyz",
        "glpat-" + "abcdefghij0123456789",
        "hf_" + "abcdefghijABCDEFGHIJ0123456789abcd",
        "-----BEGIN ENCRYPTED PRIVATE KEY-----",
        "Authorization: Basic dXNlcjpwYXNzd29yZA==",
        "curl -s -u admin:hunter22 https://x",
        "curl --user 'admin:hunter22' https://x",
        "https://hooks.slack.com/services/" + "T00000000/B00000000/abcdefghijklmnop",
        'password = "correct horse battery"',
        "password = 'my$ecret'",
        "Authorization: Basic ajpqampq",
        "curl -H 'authorization: basic YTpi' https://x",
        "curl --user 'admin:pa$word' https://x",
        "curl -u $USER:hunter22 https://x",
        "curl -sSu admin:hunter22 https://x",
        'password = "secret garden"',
        "password = '<3 my cat'",
        "curl --user 'admin:secret garden' https://x",
        'curl --user "admin:secret garden" https://x',
        'curl --user "admin:hunter22',  # cut off
        "curl --user 'admin:hunter22",
        "xapp-" + "1-A0000000000-1111111111111-abcdef0123456789",
        "-----BEGIN PGP PRIVATE KEY BLOCK-----",
    ):
        assert store.find_secret(bad), bad
    for fine in (
        "curl -u $USER:$PASS https://x",
        "docker run -u 1000:1000 app",
        "Authorization: Basic auth is used",
        "Authorization: Basic Authentication is supported",
        "Authorization: Basic credentials are required",
        'curl -u "admin:${PASS}" https://x',
        "curl -u 'admin:$PASS' https://x",
        'password = "$(cat file)"',
        'password = "required"',
        'password="changeme"',
        "curl -u user:password https://x",
        "curl -u 'user:<password>' https://x",
        'curl -u "user:password" https://x',
        "curl -u user:<your token> https://x",
    ):
        assert not store.find_secret(fine), fine


def test_a_private_key_is_removed_whole():
    rows = "\n".join(["b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ" + "Ab+/" * 5] * 4)
    for kind in ("OPENSSH PRIVATE KEY", "PRIVATE KEY", "PGP PRIVATE KEY BLOCK"):
        key = f"-----BEGIN {kind}-----\n{rows}\n-----END {kind}-----"
        assert store.redact(f"a\n{key}\nb") == "a\n[REDACTED]\nb"
        assert store.redact("a " + " ".join(key.split("\n")) + " b") == "a [REDACTED] b"
        assert store.redact("a\n" + key[:200]) == "a\n[REDACTED]"  # cut off


def test_a_cut_off_encrypted_key_is_removed_too():
    rows = "\n".join(["b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ" + "Ab+/" * 5] * 3)
    for kind, head in (
        ("RSA PRIVATE KEY", "Proc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0123456789ABCDEF\n"),
        ("PGP PRIVATE KEY BLOCK", "Version: GnuPG v2\nComment: my key\n"),
    ):
        key = f"-----BEGIN {kind}-----\n{head}\n{rows}"
        assert store.redact("a\n" + key) == "a\n[REDACTED]"
        assert store.redact("a " + " ".join(key.split())) == "a [REDACTED]"


def test_an_upgrade_forgets_old_rows_with_secrets_it_did_not_know():
    path = os.path.join(store.mem_root(), "global", "z.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(
            "## zebra deployment SECRETHEAD\nsee the vault\n\n## zebra login\nuse SECRETBODY here\n\n## zebra stays\nolder text\n"
        )
    index.sweep()
    with open(path, "w", encoding="utf-8") as f:
        f.write("## zebra deployment\nuse the vault\n")
    con = index.connect()
    index.sweep(con)
    token = "github_" + "pat_" + "a" * 35
    for column, word in (("claim", "SECRETHEAD"), ("body", "SECRETBODY")):
        row = con.execute(f"select id, claim, body from chunks where {column} like ?", (f"%{word}%",)).fetchone()
        con.execute("insert into fts(fts, rowid, claim, body) values('delete',?,?,?)", row)
        con.execute(f"update chunks set {column}=replace({column}, ?, ?) where id=?", (word, token, row[0]))
        con.execute("insert into fts(rowid, claim, body) select id, claim, body from chunks where id=?", (row[0],))
    con.execute("pragma user_version=3")
    index.sweep(con)
    assert token not in str(con.execute("select claim, body from chunks").fetchall())
    assert not con.execute("select 1 from fts where fts match ?", (f'"{token}"',)).fetchall()
    assert con.execute("select 1 from chunks where claim like '%zebra stays%' and current=0").fetchone()
    con.execute("insert into fts(fts) values('integrity-check')")


def test_a_secret_in_a_heading_is_not_indexed():
    token = "github_" + "pat_" + "a" * 35
    path = os.path.join(store.mem_root(), "global", "h.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"---\nname: h\ndescription: zebra {token}\n---\n## zebra uses {token}\nbody\n")
    con = index.connect()
    index.sweep(con)
    assert token not in str(con.execute("select claim, body from chunks").fetchall())
    assert token not in str(con.execute("select description from files").fetchall())


def test_a_note_that_only_mentions_a_key_header_keeps_its_text():
    text = "A PEM file starts with -----BEGIN PRIVATE KEY-----\nRotate the zebra certificate every March"
    assert store.redact(text) == "A PEM file starts with [REDACTED]\nRotate the zebra certificate every March"


def test_many_key_headers_stay_fast():
    import time

    t = time.perf_counter()
    store.redact("-----BEGIN PRIVATE KEY-----\n" * 20000)
    assert time.perf_counter() - t < 3


def test_a_busy_index_still_gives_the_session_its_digest(monkeypatch):
    from mememo import hook

    store.add_card("global", "rocket", "project", "rocket 1.0 released", "")
    index.sweep()
    real = index.connect
    monkeypatch.setattr(index, "connect", lambda: real().execute("pragma busy_timeout=50").connection)
    other = real()
    other.execute("begin immediate")
    try:
        assert "rocket 1.0 released" in hook._session_start({"cwd": os.getcwd()})[0]
    finally:
        other.execute("rollback")


def test_a_rebuild_never_shows_an_empty_index(monkeypatch):
    store.add_card("global", "rocket", "project", "rocket 1.0 released", "")
    index.sweep()
    seen, real = [], index._sweep

    def spy(*a):
        seen.append(index.connect().execute("select count(*) from chunks where current=1").fetchone()[0])
        return real(*a)

    monkeypatch.setattr(index, "_sweep", spy)
    index.reindex()
    assert seen == [1] and claims("rocket")[0] == "rocket 1.0 released"


def test_a_git_file_with_odd_bytes_does_not_break_the_lane(tmp_path):
    (tmp_path / "co").mkdir()
    (tmp_path / "co" / ".git").write_bytes(b"gitdir: \xff\xfe/x\n")
    assert store.lane_for(str(tmp_path / "co")).startswith("dirs/")
