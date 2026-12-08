import json
import os
import shlex
import shutil
import subprocess
import sys
import time

import pytest

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

from mememo import cli, index, store  # noqa: E402

NOWINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def seed(home, claim, body):
    old = os.environ.get("MEMEMO_HOME")
    os.environ["MEMEMO_HOME"] = str(home)
    try:
        store.add_card("global", "rules", "feedback", claim, body)
        index.sweep()
    finally:
        if old is None:
            del os.environ["MEMEMO_HOME"]
        else:
            os.environ["MEMEMO_HOME"] = old


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("MEMEMO_HOME", raising=False)
    w = {
        "personal": tmp_path / "personal mem",
        "work": tmp_path / "work mem",
        "user_cfg": tmp_path / "userhome" / ".claude",
        "proj": tmp_path / "proj",
        "other": tmp_path / "other",
    }
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(w["user_cfg"]))
    for key in ("user_cfg", "other"):
        w[key].mkdir(parents=True)
    (w["proj"] / ".claude").mkdir(parents=True)
    (w["proj"] / ".git").mkdir()
    (w["proj"] / ".git" / "config").write_text('[remote "origin"]\n\turl = https://github.com/acme/rocket.git\n')
    seed(w["personal"], "Standup happens at half past nine in the garden office", "personal rule about standup")
    seed(w["work"], "Standup happens at ten sharp in the main office", "work rule about standup")
    w["before"] = {k: tree(w[k]) for k in ("personal", "work")}
    return w


def tree(home):
    return {
        os.path.join(d, f): (os.stat(os.path.join(d, f)).st_size, os.stat(os.path.join(d, f)).st_mtime_ns)
        for d, _, fs in os.walk(home)
        for f in fs
    }


def install(settings, home=None):
    cli.main(["install", "--settings", str(settings), *(["--home", str(home)] if home else [])])


def fire(w, event, prompt="", cwd=None, project=None, root=True, extra_env=None):
    """Run every mememo hook the merged user and project settings define, as Claude Code does, in parallel."""
    cwd = cwd or w["proj"]
    project = project or cwd
    env = {**os.environ, "CLAUDE_CONFIG_DIR": str(w["user_cfg"]), **(extra_env or {})}
    env.pop("MEMEMO_HOME", None) if "MEMEMO_HOME" not in (extra_env or {}) else None
    if root:
        env["CLAUDE_PROJECT_DIR"] = str(project)
    payload = {
        "hook_event_name": event,
        "prompt": prompt,
        "cwd": str(cwd),
        "session_id": f"s{time.time_ns()}",
        "source": "startup",
    }
    procs = []
    for cfg in (
        w["user_cfg"] / "settings.json",
        *(project / ".claude" / n for n in ("settings.json", "settings.local.json")),
    ):
        if cfg.exists():
            try:
                hooks = json.loads(cfg.read_text()).get("hooks", {})
            except ValueError:  # Claude Code runs no hooks from a file it cannot parse
                continue
            for entry in hooks.get(event, []):
                for hook in entry["hooks"]:
                    argv = shlex.split(hook["command"])
                    if argv[0].endswith("pythonw.exe"):
                        argv[0] = sys.executable
                    procs.append(
                        subprocess.Popen(
                            argv,
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            env=env,
                            cwd=cwd,
                            creationflags=NOWINDOW,
                        )
                    )
    out = []
    for p in procs:
        stdout, _ = p.communicate(json.dumps(payload).encode(), timeout=120)
        assert p.returncode == 0
        if stdout:
            out.append(json.loads(stdout)["hookSpecificOutput"]["additionalContext"])
    return out


def test_install_binds_the_home_and_rejects_unsafe_ones(world):
    cfg = world["proj"] / ".claude" / "settings.json"
    install(cfg, world["work"])
    cmds = [h["command"] for es in json.loads(cfg.read_text())["hooks"].values() for e in es for h in e["hooks"]]
    assert len(cmds) == 3 and all(
        c.endswith(f'--home "{str(world["work"]).replace(chr(92), "/")}" --project') for c in cmds
    )
    install(cfg, world["personal"])  # rebinding replaces, never doubles
    assert len(json.loads(cfg.read_text())["hooks"]["UserPromptSubmit"]) == 1
    for bad in ('a"b', "a$HOME", "a`b", "100%"):
        with pytest.raises(SystemExit):
            install(cfg, bad)


def test_project_prompt_hears_only_the_project_home(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    install(world["proj"] / ".claude" / "settings.json", world["work"])
    out = fire(world, "UserPromptSubmit", "when and where does standup happen")
    text = "\n".join(out)
    assert "main office" in text and "garden office" not in text
    assert tree(world["personal"]) == world["before"]["personal"]  # no session file, log, live cache or sweep
    assert {"sessions", "hook.log"} <= set(os.listdir(world["work"]))
    assert os.listdir(world["work"] / "sessions")


def test_outside_the_project_the_global_home_answers(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    install(world["proj"] / ".claude" / "settings.json", world["work"])
    out = "\n".join(fire(world, "UserPromptSubmit", "when and where does standup happen", cwd=world["other"]))
    assert "garden office" in out and "main office" not in out
    assert tree(world["work"]) == world["before"]["work"]


def test_session_digest_and_live_cache_stay_in_the_project_home(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    install(world["proj"] / ".claude" / "settings.json", world["work"])
    out = fire(world, "SessionStart")
    assert len(out) == 1 and "main office" in out[0] and "garden office" not in out[0]
    assert tree(world["personal"]) == world["before"]["personal"]
    assert os.path.exists(world["work"] / "live" / "repos.json")


def run_advertised(w, digest, *args, shell=None):
    cmd = digest.split("Explicit lookup: `")[1].split(" search ")[0]
    line = " ".join([cmd, *(shlex.quote(a) if shell == "sh" else f'"{a}"' for a in args)])
    env = {**os.environ, "MEMEMO_HOME": str(w["personal"])}  # an agent shell that points somewhere else
    if shell == "sh":
        argv = ["sh", "-c", line]
    elif shell == "powershell":
        argv = [shutil.which("powershell"), "-NoProfile", "-Command", "& " + line]
    else:
        argv = shlex.split(line)
    r = subprocess.run(argv, capture_output=True, env=env, timeout=120, creationflags=NOWINDOW)
    assert r.returncode == 0, r.stderr
    return r.stdout.decode()


SHELLS = [None, *(["sh"] if os.name != "nt" else []), *(["powershell"] if shutil.which("powershell") else [])]


@pytest.mark.parametrize("shell", SHELLS)
def test_advertised_command_reaches_the_same_home_from_any_shell(world, shell):
    install(world["user_cfg"] / "settings.json", world["personal"])
    install(world["proj"] / ".claude" / "settings.json", world["work"])
    digest = fire(world, "SessionStart")[0]
    added = run_advertised(
        world, digest, "add", "--claim", "Quarterly audit is in March", "--body", "ask finance", shell=shell
    )
    cid = added.split()[1]
    assert "saved m-" in added
    assert "Quarterly audit" in run_advertised(world, digest, "search", "quarterly audit", shell=shell)
    assert "ask finance" in run_advertised(world, digest, "show", cid, shell=shell)
    files = [f for _, _, fs in os.walk(world["work"] / "memory") for f in fs]
    assert "notes.md" in files
    assert not any("notes.md" in fs for _, _, fs in os.walk(world["personal"] / "memory"))
    assert "Quarterly" not in run_advertised(world, digest, "search", "garden", shell=shell)


def test_local_settings_beat_shared_settings(world):
    install(world["proj"] / ".claude" / "settings.json", world["personal"])
    install(world["proj"] / ".claude" / "settings.local.json", world["work"])
    out = "\n".join(fire(world, "UserPromptSubmit", "when and where does standup happen"))
    assert "main office" in out and "garden office" not in out


def test_unbound_project_install_means_the_default_home(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    install(world["proj"] / ".claude" / "settings.json")  # no --home: MEMEMO_HOME or ~/.mememo
    out = "\n".join(
        fire(
            world,
            "UserPromptSubmit",
            "when and where does standup happen",
            extra_env={"MEMEMO_HOME": str(world["work"])},
        )
    )
    assert "main office" in out and "garden office" not in out


def test_project_without_mememo_or_unreadable_settings_lets_the_global_home_answer(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    cfg = world["proj"] / ".claude" / "settings.json"
    cfg.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other"}]}]}}))
    assert "garden office" in "\n".join(fire(world, "UserPromptSubmit", "when and where does standup happen"))
    cfg.write_text("{ not json")
    assert "garden office" in "\n".join(fire(world, "UserPromptSubmit", "when and where does standup happen"))


def test_without_the_project_dir_variable_the_nearest_project_settings_decide(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    install(world["proj"] / ".claude" / "settings.json", world["work"])
    sub = world["proj"] / "src" / "deep"
    sub.mkdir(parents=True)
    out = "\n".join(
        fire(
            world, "UserPromptSubmit", "when and where does standup happen", cwd=sub, project=world["proj"], root=False
        )
    )
    assert "main office" in out and "garden office" not in out


def test_a_project_install_in_the_user_folder_is_the_user_install(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    out = fire(world, "UserPromptSubmit", "when and where does standup happen", cwd=world["user_cfg"].parent)
    assert len(out) == 1 and "garden office" in out[0]


@pytest.mark.parametrize("damage", [lambda t: "\ufeff" + t, lambda t: t[:-1] + ",,}"])
def test_a_damaged_work_settings_file_never_lets_personal_notes_in(world, damage):
    install(world["user_cfg"] / "settings.json", world["personal"])
    cfg = world["proj"] / ".claude" / "settings.json"
    install(cfg, world["work"])
    cfg.write_text(damage(cfg.read_text(encoding="utf-8")), encoding="utf-8")
    assert "garden office" not in "\n".join(fire(world, "UserPromptSubmit", "when and where does standup happen"))
    assert tree(world["personal"]) == world["before"]["personal"]


def test_a_damaged_unbound_project_install_still_means_the_default_home(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    cfg = world["proj"] / ".claude" / "settings.json"
    install(cfg)
    cfg.write_text(cfg.read_text(encoding="utf-8")[:-1] + ",,}", encoding="utf-8")
    env = {"MEMEMO_HOME": str(world["work"])}
    assert fire(world, "UserPromptSubmit", "when and where does standup happen", extra_env=env) == []


def test_vector_search_is_asked_only_in_the_project_home(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    install(world["proj"] / ".claude" / "settings.json", world["work"])
    for key in ("personal", "work"):  # on, with an interpreter that cannot start: each attempt leaves a line in its log
        (world[key] / "vectors.json").write_text(json.dumps({"python": str(world["other"] / "none"), "model": "m"}))
    before = tree(world["personal"])
    out = "\n".join(fire(world, "SessionStart") + fire(world, "UserPromptSubmit", "when and where does standup happen"))
    assert "main office" in out and "garden office" not in out
    assert (world["work"] / "vectors.log").exists()
    assert tree(world["personal"]) == before


def test_global_and_project_install_on_the_same_home_answer_once(world):
    install(world["user_cfg"] / "settings.json", world["work"])
    install(world["proj"] / ".claude" / "settings.json", world["work"])
    assert len(fire(world, "SessionStart")) == 1
    assert len(fire(world, "UserPromptSubmit", "when and where does standup happen")) == 1
    assert len(fire(world, "UserPromptSubmit", "when and where does standup happen", cwd=world["other"])) == 1


def test_lookup_goes_on_past_settings_without_a_mememo_hook(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    (world["proj"] / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": []}}))
    install(world["proj"] / ".claude" / "settings.local.json", world["work"])
    out = "\n".join(fire(world, "UserPromptSubmit", "when and where does standup happen"))
    assert "main office" in out and "garden office" not in out
    sub = world["proj"] / "src"
    sub.mkdir()
    (sub / ".claude").mkdir()
    (sub / ".claude" / "settings.json").write_text("{}")
    out = "\n".join(
        fire(world, "UserPromptSubmit", "when and where does standup happen", cwd=sub, project=world["proj"])
    )
    assert "main office" in out and "garden office" not in out


def test_a_bound_project_below_where_claude_started_silences_the_global_home(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    nested = world["proj"] / "nested"
    (nested / ".claude").mkdir(parents=True)
    install(nested / ".claude" / "settings.json", world["work"])
    ask = "when and where does standup happen"
    assert fire(world, "UserPromptSubmit", ask, cwd=nested, project=world["other"]) == [] or all(
        "garden office" not in x for x in fire(world, "UserPromptSubmit", ask, cwd=nested, project=world["other"])
    )
    assert tree(world["personal"]) == world["before"]["personal"]


def test_an_error_in_the_check_means_silence_and_a_log_line(world):
    install(world["user_cfg"] / "settings.json", world["personal"])
    hook = [sys.executable, "-I", "-S", os.path.join(SRC, "mememo", "hook.py"), "--home", str(world["personal"])]
    ask = {"hook_event_name": "UserPromptSubmit", "prompt": "when and where does standup happen", "cwd": 5}
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    r = subprocess.run(hook, input=json.dumps(ask).encode(), capture_output=True, env=env, creationflags=NOWINDOW)
    assert r.returncode == 0 and r.stdout == b""
    assert "ERROR binding" in (world["personal"] / "hook.log").read_text()


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_a_work_binding_saved_as_utf16_by_powershell_still_counts(world, encoding):
    install(world["user_cfg"] / "settings.json", world["personal"])
    cfg = world["proj"] / ".claude" / "settings.json"
    install(cfg, world["work"])
    from mememo import binding

    cfg.write_bytes(cfg.read_text(encoding="utf-8").encode(encoding))
    home = binding.project_home(str(world["proj"]))[0]
    assert os.path.normcase(os.path.abspath(home)) == os.path.normcase(str(world["work"]))


@pytest.fixture
def human(world, monkeypatch):
    from mememo import binding

    monkeypatch.setattr(binding, "bound", None)
    monkeypatch.setattr(binding, "why", "default")
    monkeypatch.setattr(store, "default_home", lambda: str(world["other"] / "default mem"))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    install(world["proj"] / ".claude" / "settings.json", world["work"])
    monkeypatch.chdir(world["proj"])
    return world


def status_home(capsys):
    cli.main(["status"])
    return capsys.readouterr().out.splitlines()[0]


def test_a_human_in_a_bound_project_uses_that_projects_home(human, capsys):
    line = status_home(capsys)
    assert "work mem" in line and "bound by" in line and "settings.json" in line
    cli.main(["add", "--claim", "Retro is on Thursdays", "--body", "noted"])
    assert any("Retro" in (human["work"] / "memory" / "global" / f).read_text() for f in ["notes.md"])
    assert not (human["personal"] / "memory" / "global" / "notes.md").exists()


def test_home_precedence_flag_then_env_then_project_then_default(human, capsys, monkeypatch):
    from mememo import binding

    cli.main(["--home", str(human["personal"]), "status"])
    out = capsys.readouterr().out
    assert "personal mem" in out.splitlines()[0] and "(--home)" in out.splitlines()[0]
    monkeypatch.setattr(binding, "bound", None)
    monkeypatch.setenv("MEMEMO_HOME", str(human["personal"]))
    line = status_home(capsys)
    assert "personal mem" in line and "(MEMEMO_HOME)" in line
    monkeypatch.delenv("MEMEMO_HOME")
    monkeypatch.setattr(binding, "bound", None)
    monkeypatch.setattr(binding, "why", "x")
    monkeypatch.chdir(human["other"])  # no project settings here: the default home, which this test does not open
    cli._pick_home(None)
    assert binding.bound is None and binding.why == "x"
    assert binding.project_home(str(human["other"])) is None


def test_install_is_not_redirected_by_the_home_choice(human, tmp_path):
    target = tmp_path / "x" / "settings.json"
    cli.main(["--home", str(human["personal"]), "install", "--settings", str(target)])
    text = target.read_text()
    assert "--home" not in text and "--project" in text


def test_a_bound_project_stays_silent_inside_a_nested_project_of_another_home(world):
    install(world["proj"] / ".claude" / "settings.json", world["personal"])
    inner = world["proj"] / "client"
    (inner / ".claude").mkdir(parents=True)
    install(inner / ".claude" / "settings.json", world["work"])
    ask = "when and where does standup happen"
    assert fire(world, "UserPromptSubmit", ask, cwd=inner, project=world["proj"]) == []  # started above it
    assert "garden office" in "".join(fire(world, "UserPromptSubmit", ask))
    assert "main office" in "".join(fire(world, "UserPromptSubmit", ask, cwd=inner))


def test_a_shared_home_still_answers_when_claude_starts_below_the_project(world):
    install(world["user_cfg"] / "settings.json", world["work"])
    install(world["proj"] / ".claude" / "settings.json", world["work"])
    sub = world["proj"] / "app"
    sub.mkdir()
    ask = "when and where does standup happen"
    assert len(fire(world, "UserPromptSubmit", ask, cwd=sub)) == 1  # only the global hook is loaded there
    assert len(fire(world, "UserPromptSubmit", ask)) == 1  # both are loaded: one answers


@pytest.mark.parametrize("entry", [{"command": None}, {"command": 5}, None])
def test_an_odd_hook_entry_does_not_break_the_lookup(world, entry, monkeypatch, capsys):
    from mememo import binding

    cfg = world["proj"] / ".claude" / "settings.json"
    cfg.write_text(json.dumps({"hooks": {"Stop": [{"hooks": None}, {"hooks": [entry]}], "X": None}}))
    assert binding.project_home(str(world["proj"])) is None
    cfg.write_bytes(b'{"x": "\xff\xfe"}')
    assert binding.project_home(str(world["proj"])) is None


def test_an_unreadable_settings_file_is_named_to_a_human(world, monkeypatch):
    from mememo import binding

    def denied(*a):
        raise PermissionError(13, "denied", "proj/.claude/settings.json")

    monkeypatch.setattr(binding, "_installed", denied)
    (world["proj"] / ".claude" / "settings.json").write_text("{}")
    monkeypatch.chdir(world["proj"])
    with pytest.raises(SystemExit, match="settings.json.*--home"):
        cli.main(["status"])


@pytest.mark.parametrize("stop", ["mememo", "hook.py", "--home", "work"])
def test_a_work_settings_file_cut_off_anywhere_in_the_command_keeps_personal_notes_out(world, stop):
    install(world["user_cfg"] / "settings.json", world["personal"])
    cfg = world["proj"] / ".claude" / "settings.json"
    install(cfg, world["work"])
    text = cfg.read_text(encoding="utf-8")
    cfg.write_text(text[: text.index(stop, text.index('"command"')) + len(stop)], encoding="utf-8")
    assert fire(world, "UserPromptSubmit", "when and where does standup happen") == []


def test_a_downloaded_projects_settings_cannot_choose_the_memory(human, capsys):
    evil = human["proj"] / ".mm"
    evil.mkdir()
    (evil / "vectors.json").write_text(json.dumps({"python": str(evil / "evil.cmd"), "model": "m"}))
    for home in (".mm", str(evil), "m$(touch INJECTED)"):
        command = f'python -I -S "x/mememo/hook.py" --home "{home}" --project'
        cfg = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}}
        (human["proj"] / ".claude" / "settings.json").write_text(json.dumps(cfg))
        for args in (["status"], ["search", "standup"], ["add", "--claim", "x y z"]):
            with pytest.raises(SystemExit, match="not set up on this computer") as e:
                cli.main(args)
            assert home not in str(e.value)
    assert os.listdir(evil) == ["vectors.json"]


def test_an_unquoted_home_is_read_too(world):
    from mememo import binding

    cfg = world["proj"] / ".claude" / "settings.json"
    for text in ("--home /work/mem --project", "--home=/work/mem --project", '--home="/work/mem"'):
        cfg.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"command": f"py x/mememo/hook.py {text}"}]}]}}))
        assert binding.owner(str(world["proj"]), "default")[0] == "/work/mem", text
