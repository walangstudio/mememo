"""Bind hooks and the advertised command to one memory home, so work and personal memory never mix. Stdlib only.

Claude Code merges user, project and local hooks and runs every match, so a global install and a project install both
fire in a project. A hook therefore looks for a mememo hook in the project's own settings: when that names another home,
the hook stays silent and only the more specific home answers.
"""

import json
import os
import re

from . import store

bound = None
_UNSAFE = re.compile(r'["`$%\r\n]')  # inside double quotes in bash, PowerShell or cmd these would be expanded
_HOME_ARG = re.compile(r'--home\s+"([^"]+)"')


def clean(path):
    return os.path.abspath(os.path.expanduser(path)).replace("\\", "/")


def check(path):
    if _UNSAFE.search(path):
        raise ValueError(f'a home folder cannot contain any of: " ` $ %: {path!r}')
    return path


def bind(path):
    global bound
    bound = os.environ["MEMEMO_HOME"] = clean(path)


def argument():
    return f' --home "{bound}"' if bound else ""


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _installed_home(path, default):
    """The home the first mememo hook in a settings file is bound to, or None without one."""
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    try:
        cfg = json.loads(text)
    except ValueError:  # Claude Code may skip this file, but another home's notes must still stay out of the project
        if not ("mememo" in text and "hook.py" in text):
            return None
        m = _HOME_ARG.search(text.replace('\\"', '"'))
        return m.group(1) if m else default
    for entries in cfg.get("hooks", {}).values():
        for entry in entries:
            for hook in entry.get("hooks", []):
                cmd = hook.get("command", "")
                if "mememo" in cmd and "hook.py" in cmd:
                    m = _HOME_ARG.search(cmd)
                    return m.group(1) if m else default
    return None


def _owner(cwd, default):
    """The home bound by the project's own settings (local before shared), or None."""
    user = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), "settings.json")
    root = os.environ.get("CLAUDE_PROJECT_DIR")
    d = os.path.abspath(root or cwd or os.getcwd())
    while True:
        files = [os.path.join(d, ".claude", n) for n in ("settings.local.json", "settings.json")]
        files = [p for p in files if os.path.isfile(p) and not _same(p, user)]
        for p in files:
            try:
                home = _installed_home(p, default)
            except (OSError, ValueError, AttributeError, TypeError):
                continue
            if home:
                return home
        parent = os.path.dirname(d)
        # ponytail: without CLAUDE_PROJECT_DIR the nearest folder with project settings stands in for the project root
        if files or root or parent == d:
            return None
        d = parent


def yields(data, default):
    """True when another home is bound by this project's own settings and this hook is not it."""
    try:
        owner = _owner(data.get("cwd"), default)
        return bool(owner) and not _same(owner, store.home())
    except Exception:
        return False
