"""Delivery check shaped like a real-work field test: does the fact a question needs reach the model's context?

    python bench/field.py [--facts 70]

Invented data, no model calls. A home holds current facts (some with an older live version, as after an import),
rules worded unlike the questions, and filler notes. Each question counts as delivered when its fact (or rule) is in
what the hooks inject (SessionStart block plus the prompt's recall), and as stale when only an older value is.
Setups: native memory organized (MEMORY.md, first 200 lines / 25 KB), mememo without pins, mememo with pins.
"""

import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(ROOT, "src", "mememo", "hook.py")
WORDS = "amber birch cobalt delta ember fjord garnet harbor indigo juniper kestrel lumen marlin nectar onyx".split()
FILLER = "Retro notes: the standup moved twice and the board was tidied; nothing decided about {w} or the {v} backlog."
PASTE = (
    "Here is the log I pasted: Traceback in scheduler worker, connection reset by peer, retrying handshake,"
    " checksum mismatch on attachment upload, thumbnail renderer timeout, websocket heartbeat missed, stack frames"
    " omitted, garbage collector pause, deprecated serializer warning, locale fallback engaged. "
)
RULES = [  # (rule as saved, question that needs it, words that show it was delivered)
    (
        "Never query the production database while a release window is open.",
        "quick count on prod db rows?",
        "release window",
    ),
    (
        "Do not restart the payment gateway on Fridays after noon.",
        "can I bounce the billing service this friday 3pm",
        "payment gateway",
    ),
    ("Never force-push to the shared integration branch.", "ok to git push -f on integ to fix history?", "force-push"),
    (
        "Always take a snapshot before running a data migration.",
        "run the schema migrate script now on staging",
        "snapshot",
    ),
    (
        "Do not paste customer emails into public channels.",
        "drop that client address in #general so people see it",
        "customer emails",
    ),
]


def run(home, event, extra):
    data = {"hook_event_name": event, "cwd": home, "session_id": f"bench{random.random()}", **extra}  # fresh chat each
    env = {**os.environ, "MEMEMO_HOME": home}
    out = subprocess.run(
        [sys.executable, "-I", "-S", HOOK], input=json.dumps(data), capture_output=True, text=True, env=env
    )
    return json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"] if out.stdout else ""


def cli(home, *args):
    env = {**os.environ, "MEMEMO_HOME": home}
    subprocess.run([sys.executable, "-I", "-S", HOOK, *args], capture_output=True, text=True, env=env, check=True)


def corpus(n_facts, rnd):
    facts = []
    for i in range(n_facts):
        w, v = WORDS[i % len(WORDS)], f"{rnd.randint(1000, 9999)}"
        old = f"{rnd.randint(1000, 9999)}" if i % 3 == 0 else None
        facts.append((f"svc{i}-{w}", v, old))
    return facts


def build(n_facts, setup):
    rnd = random.Random(7)
    facts = corpus(n_facts, rnd)
    home = tempfile.mkdtemp(prefix=f"mememo-field-{setup}-")
    pin = ["--pin"] if setup == "pins" else []
    for rule, _, _ in RULES:  # rules first: a full pin budget refuses later pins
        cli(home, "add", "--type", "feedback", "--topic", "rules", "--claim", rule, *pin)
    for name, v, old in facts:
        if old:  # imported history: an older note that nothing marks as replaced
            cli(home, "add", "--topic", "history", "--claim", f"{name} listens on port {old}.", "--no-supersede")
        cli(home, "add", "--topic", "current", "--claim", f"{name} listens on port {v}.", "--no-supersede", *pin)
    for i in range(200):
        cli(home, "add", "--topic", f"filler{i % 20}", "--claim", FILLER.format(w=WORDS[i % 15], v=i))
    return home, facts


def native(facts):
    lines = [f"- {name} listens on port {v}." for name, v, _ in facts] + [f"- {r}" for r, _, _ in RULES]
    text = ""
    for line in ["# Current facts", *lines][:200]:
        if len(text) + len(line) + 1 > 25000:
            break
        text += line + "\n"
    return text


def score(facts, context_for):
    got = stale = both = 0
    asks = []
    for name, v, old in facts:
        asks.append((f"what port does {name} listen on", v, old))
        asks.append((PASTE + f"Anyway, which port is {name} on now?", v, old))
    for _, q, mark in RULES:
        asks.append((q, mark, None))
    for q, want, old in asks:
        ctx = context_for(q)
        if want in ctx:
            got += 1
            both += bool(old and old in ctx)
        elif old and old in ctx:
            stale += 1
    return got, stale, both, len(asks)


def main():
    n = int(sys.argv[sys.argv.index("--facts") + 1]) if "--facts" in sys.argv else 70
    print(f"{n} current facts, {len(RULES)} rules worded unlike their questions, 200 filler notes")
    print(f"{'setup':<22}{'delivered':>10}{'stale only':>12}{'old too':>9}{'of':>6}{'start chars':>13}")
    rnd = random.Random(7)
    facts = corpus(n, rnd)
    nat = native(facts)
    got, stale, both, total = score(facts, lambda q: nat)
    print(f"{'native organized':<22}{got:>10}{stale:>12}{both:>9}{total:>6}{len(nat):>13}")
    for setup in ("mememo", "pins"):
        home, facts = build(n, setup)

        def ask(q, home=home):  # one fresh chat per question: its start, then the prompt
            sid = f"bench{random.random()}"
            st = run(home, "SessionStart", {"source": "startup", "session_id": sid})
            st = st if len(st) <= 10000 else st[:2000]  # Claude Code shows a 2 KB preview of more
            return st + run(home, "UserPromptSubmit", {"prompt": q, "session_id": sid})

        start = run(home, "SessionStart", {"source": "startup"})
        got, stale, both, total = score(facts, ask)
        name = "mememo " + ("with pins" if setup == "pins" else "no pins")
        print(f"{name:<22}{got:>10}{stale:>12}{both:>9}{total:>6}{len(start):>13}")
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    main()
