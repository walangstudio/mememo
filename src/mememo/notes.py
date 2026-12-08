"""Every live note about a project, for tools that need all of them. Stdlib only."""

import os
import sys

from . import live

FIELDS = ("ref", "date", "type", "lane", "path", "claim", "body", "src")


def _lane(con, arg):
    """(lane or None, repo name or None). A bare name or owner/name picks the repo's lane; a lane is taken as is."""
    lanes = [r[0] for r in con.execute("select distinct lane from files")]
    arg = arg.strip("/")
    if arg in lanes or arg == "global":
        return arg, arg if arg.startswith("repos/") else None
    low = arg.lower()
    found = [k for k in lanes if k.startswith("repos/") and low in (k, k[6:], k.rsplit("/", 1)[1])]
    if len(found) > 1:
        sys.exit(f"mememo: which repo is {arg!r}? Lanes: {', '.join(sorted(found))}")
    return (found[0], found[0]) if found else (None, low)


def collect(con, arg):
    lane, repo = _lane(con, arg)
    rows = con.execute(
        "select card_id, date, type, lane, path, claim, body, src from chunks"
        " where current=1 and superseded=0 order by id"
    ).fetchall()
    out, cards = [], {}
    for cid, date, type_, lane_, path, claim, body, src in rows:
        stem = os.path.splitext(os.path.basename(path))[0]
        if lane_ != lane and lane_.startswith("repos/") and repo and lane_.rsplit("/", 1)[1] == repo.rsplit("/", 1)[-1]:
            continue  # another owner's repo of the same name
        if not (lane_ == lane or (repo and live.names(repo, f"{stem} {claim}"))):
            continue
        if cid in cards:  # a long card is stored in pieces
            cards[cid]["body"] += "\n\n" + body
            continue
        note = dict(zip(FIELDS, (cid or path, date, type_, lane_, path, claim, body, src)))
        out.append(note)
        if cid:
            cards[cid] = note
    out.sort(key=lambda n: (n["path"], n["ref"]))
    return sorted(out, key=lambda n: n["date"] or "", reverse=True)
