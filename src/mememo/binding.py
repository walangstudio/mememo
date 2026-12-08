"""Bind hooks and the advertised command to one memory home, so work and personal memory never mix. Stdlib only.

Claude Code merges user, project and local hooks and runs every match, so a global install and a project install both
fire in a project. A hook without --project (the global one) therefore looks for a mememo hook in the project's own
settings and stays silent when it finds one: the project hook answers, whatever home it is bound to.
"""

import json
import os
import re

from . import store

bound = None  # the home given with --home (or inferred for a human), else the default
project = False  # this hook was installed in a project's settings: it always answers
why = "default"
_UNSAFE = re.compile(r'["`$%\r\n]')  # inside double quotes in bash, PowerShell or cmd these would be expanded
_HOME_ARG = re.compile(r'--home\s+"([^"]+)"')


def clean(path):
    return os.path.abspath(os.path.expanduser(path)).replace("\\", "/")


def check(path):
    if _UNSAFE.search(path):
        raise ValueError(f'a home folder cannot contain any of: " ` $ %: {path!r}')
    return path


def bind(path, reason="--home"):
    global bound, why
    bound, why = clean(path), reason
    os.environ["MEMEMO_HOME"] = bound


def argument():
    return f' --home "{bound}"' if bound else ""


def user_settings():
    return os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "settings.json")


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _hook_in(cmd, default):
    """(home, installed in a project) for a mememo hook command, else None."""
    if "mememo" in cmd and "hook.py" in cmd:
        m = _HOME_ARG.search(cmd)
        return (m[1] if m else default), bool(re.search(r"\s--project\b", cmd))
    return None


def _installed(path, default):
    """The first mememo hook in a settings file as (home, project flag), or None."""
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    try:
        cfg = json.loads(text)
    except ValueError:  # Claude Code may skip this file, but another home's notes must still stay out of the project
        return _hook_in(text.replace('\\"', '"'), default) if "mememo" in text else None
    hooks = cfg.get("hooks") if isinstance(cfg, dict) else None
    for entries in hooks.values() if isinstance(hooks, dict) else ():
        for entry in entries if isinstance(entries, list) else ():
            for hook in entry.get("hooks", []) if isinstance(entry, dict) else ():
                found = _hook_in(hook.get("command", "") if isinstance(hook, dict) else "", default)
                if found:
                    return found
    return None


def owner(start, default):
    """(home, project flag, settings file) of the nearest mememo hook in settings at or above start, local first."""
    users = (user_settings(), os.path.expanduser("~/.claude/settings.json"))  # a folder above the project may be ~
    d = os.path.abspath(start)
    while True:
        for name in ("settings.local.json", "settings.json"):
            p = os.path.join(d, ".claude", name)
            if os.path.isfile(p) and not any(_same(p, u) for u in users):
                found = _installed(p, default)
                if found:
                    return (*found, p)
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def yields(data, default):
    """True when this hook must stay silent because another hook of the project answers instead.

    A global hook looks above both CLAUDE_PROJECT_DIR and its cwd; a project hook only at its own project. It yields
    to a hook bound to another home and, being global, to a project hook bound to its own. When the cwd belongs to a
    bound project that Claude was not started in, that project's hook is not loaded and nothing answers.
    """
    root = os.environ.get("CLAUDE_PROJECT_DIR")
    for start in (root,) if project and root else (root, data.get("cwd") or os.getcwd()):
        found = owner(start, default) if start else None
        if found and (not _same(found[0], store.home()) or (found[1] and not project)):
            return True
    return False


def project_home(cwd):
    """(home, settings file) the project settings name for cwd, for a human typing a command there."""
    default = os.environ.get("MEMEMO_HOME") or os.path.join(os.path.expanduser("~"), ".mememo")
    for start in (os.environ.get("CLAUDE_PROJECT_DIR"), cwd):
        found = owner(start, default) if start else None
        if found:
            return found[0], found[2]
    return None
