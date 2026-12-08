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
                hooks = json.loads(cfg.read_text())["hooks"]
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
    assert len(cmds) == 3 and all(c.endswith(f'--home "{str(world["work"]).replace(chr(92), "/")}"') for c in cmds)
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
