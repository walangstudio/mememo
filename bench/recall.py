"""Recall check on an invented corpus. Builds a temporary MEMEMO_HOME, runs the real search.search, prints per group.

    python bench/recall.py [corpus.md]

Only search.search(con, prompt, lane) is called, so a ranking change inside it (vector search, say) is measured as is.
"""

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from mememo import index, search, store  # noqa: E402

CORPUS = os.path.join(HERE, "recall_corpus.md")
POSITIVE = ("exact", "reworded", "latest")


def _filler(n):
    return "\n\n".join(
        f"Routine entry {i}: the weekly sync covered parking permits, printer toner, holiday cards and the"
        " catering rota for visiting auditors, with no decisions taken and no owners assigned."
        for i in range(n)
    )


def load(path=CORPUS):
    files, questions, cur, in_q = {}, [], None, False
    with open(path, encoding="utf-8") as f:
        for line in f.read().splitlines():
            if line == "#QUESTIONS":
                in_q = True
            elif in_q:
                if line.strip():
                    group, lane, q, wants = (x.strip() for x in line.split("|"))
                    questions.append((group, lane, q, [w for w in wants.split(",") if w]))
            elif line.startswith("#FILE "):
                cur = files[line[6:].strip()] = []
            elif cur is not None:
                cur.append(_filler(int(line[8:])) if line.startswith("@filler ") else line)
    return {p: "\n".join(lines) + "\n" for p, lines in files.items()}, questions


def build(home, files):
    os.environ["MEMEMO_HOME"] = home
    for rel, text in files.items():
        full = os.path.join(store.mem_root(), *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    con = index.connect()
    index.sweep(con)
    return con


def evaluate(con, questions):
    out = {}
    for group, lane, q, wants in questions:
        refs = [h["card_id"] or h["path"] for h in search.search(con, q, lane)]
        want = [w for w in wants if not w.startswith("!")]
        never = [w[1:] for w in wants if w.startswith("!")]
        g = out.setdefault(group, {"n": 0, "hit1": 0, "hit5": 0, "false": 0, "misses": []})
        g["n"] += 1
        if want:
            g["hit1"] += bool(refs[:1]) and refs[0] in want
            g["hit5"] += any(r in want for r in refs[:5])
            if not any(r in want for r in refs[:5]):
                g["misses"].append(q)
        else:
            g["false"] += any(r in never for r in refs) if never else bool(refs)
            if (never and any(r in never for r in refs)) or (not never and refs):
                g["misses"].append(q)
    return out


def run(path=CORPUS):
    files, questions = load(path)
    with tempfile.TemporaryDirectory() as home:
        old = os.environ.get("MEMEMO_HOME")
        try:
            con = build(home, files)
            result = evaluate(con, questions)
            con.close()
        finally:
            if old is None:
                os.environ.pop("MEMEMO_HOME", None)
            else:
                os.environ["MEMEMO_HOME"] = old
    return result, len(files)


def main():
    result, nfiles = run(*sys.argv[1:2])
    print(f"{nfiles} files; false = questions that returned something unwanted (lower is better)")
    print(f"{'group':11}{'n':>3}{'hit@1':>7}{'hit@5':>7}{'false':>7}")
    for group, g in result.items():
        pos = group in POSITIVE
        print(
            f"{group:11}{g['n']:>3}{g['hit1'] if pos else '-':>7}{g['hit5'] if pos else '-':>7}"
            f"{'-' if pos else g['false']:>7}"
        )
        for q in g["misses"]:
            print(f"    {'missed' if pos else 'returned'}: {q}")


if __name__ == "__main__":
    main()
