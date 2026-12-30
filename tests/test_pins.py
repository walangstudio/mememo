import os
import re
import sys
import time

import pytest

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
sys.path.insert(0, SRC)

from mememo import cli, hook, index, search, store  # noqa: E402


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMEMO_HOME", str(tmp_path))
    return tmp_path


def add(*args):
    cli.main(["add", *args])


def start(cwd="C:/", sid="s"):
    return hook._session_start({"cwd": cwd, "session_id": sid, "source": "startup"})[0]


def pinned():
    con = index.connect()
    index.sweep(con)
    try:
        return index.pins(con, store.GLOBAL)
    finally:
        con.close()


RULE = "Never query the production database while a release window is open."


def test_a_pinned_rule_loads_at_session_start_whatever_the_prompt_says(capsys):
    add("--type", "feedback", "--topic", "rules", "--claim", RULE, "--pin")
    for i in range(400):  # more notes than the index has room for
        add("--topic", f"filler{i}", "--claim", f"Filler note {i} about standups, boards and backlog {i}.")
    ctx = start()
    assert ctx.startswith("<mememo-pinned>") and RULE in ctx
    assert ctx.index(RULE) < ctx.index("<mememo>")
    assert "(+" in ctx  # the index itself was cut


def test_a_prompt_does_not_repeat_a_pinned_note_and_never_says_memory_is_empty():
    add("--type", "feedback", "--topic", "rules", "--claim", RULE, "--pin", "--keys", "production database, release")
    start()
    text, n = hook._prompt(
        {"cwd": "C:/", "session_id": "s", "prompt": "is the production database release window open"}
    )
    assert RULE not in text and n == 0
    assert "pinned notes from session start still apply" in text


def test_the_pin_moves_to_the_note_that_replaces_it(capsys):
    add("--topic", "release", "--claim", "Release 0.9 goes live 2026-12-30.", "--keys", "release, date", "--pin")
    add("--topic", "release", "--claim", "Release 0.9 goes live 2027-01-02.", "--keys", "release, date")
    claims = [r[3] for r in pinned()]
    assert claims == ["Release 0.9 goes live 2027-01-02."]
    add("--topic", "env", "--claim", "Staging is on host-a.", "--pin")
    old = next(r[0] for r in pinned() if "host-a" in r[3])
    add("--topic", "env", "--claim", "Staging is on host-b.")
    new = capsys.readouterr().out.split("saved ")[-1].split()[0]
    cli.main(["supersede", new, old])
    assert [r[3] for r in pinned() if "Staging" in r[3]] == ["Staging is on host-b."]


def test_pin_and_unpin_an_existing_card(capsys):
    add("--claim", "Builds run on the blue runner.")
    cid = capsys.readouterr().out.split("saved ")[1].split()[0]
    cli.main(["pin", cid])
    assert [r[0] for r in pinned()] == [cid]
    cli.main(["pin", "--undo", cid])
    assert pinned() == []
    with open(store.mem_root() + "/global/notes.md", encoding="utf-8") as f:
        assert "pin:" not in f.read()


def test_over_the_budget_a_note_is_saved_unpinned_and_the_digest_says_what_it_cut(monkeypatch, capsys):
    monkeypatch.setattr(search, "PIN_CHARS", search._PIN_HEADS + 120)
    for i in range(6):
        add("--topic", "facts", "--claim", f"Fact number {i} is a current fact about service {i}.", "--pin")
    out = capsys.readouterr().out
    assert f"not pinned: pinned notes would pass {search.PIN_CHARS} chars" in out
    n = len(pinned())
    assert 0 < n < 6
    with open(store.mem_root() + "/global/facts.md", "a", encoding="utf-8") as f:  # pinned by hand past the budget
        f.write(
            "\n## "
            + "A fact pinned by hand that is long enough to pass the small budget. " * 3
            + "\nid: m-hand1 | date: 2026-12-24 | pin: yes\nx\n"
        )
    assert "pinned notes not shown" in start()


def test_an_old_pinned_fact_is_marked_for_checking_but_a_rule_is_not():
    os.makedirs(store.mem_root() + "/global", exist_ok=True)
    with open(store.mem_root() + "/global/old.md", "w", encoding="utf-8") as f:
        f.write(
            "---\ndescription: old\nmetadata:\n  type: project\n---\n"
            "\n## Release 0.8 is current.\nid: m-old1 | date: 2026-11-01 | pin: yes\nx\n"
            "\n## Never skip the checklist.\nid: m-old2 | date: 2026-11-01 | type: feedback | pin: yes\nx\n"
        )
    con = index.connect()
    index.sweep(con)
    block, _ = search.pinned_block(con, store.GLOBAL, today="2026-12-24")
    con.close()
    assert "- Release 0.8 is current. (2026-11-01, check: 53 days old, details: show m-old1)\n" in block
    assert "- Never skip the checklist. (details: show m-old2)\n" in block  # a body: its id, one show away
    assert "if one conflicts with what is asked, say so" in block


def test_a_pinned_line_never_takes_more_than_its_budgeted_cost_whatever_its_id():
    os.makedirs(store.mem_root() + "/global", exist_ok=True)
    long_id = "m-" + "a" * 40
    with open(store.mem_root() + "/global/ids.md", "w", encoding="utf-8") as f:
        f.write(
            "---\ndescription: ids\nmetadata:\n  type: project\n---\n"
            f"\n## Release 0.8 is current.\nid: {long_id} | date: 2020-01-01 | pin: yes\nx\n"
            f"\n## Never skip the checklist.\nid: {long_id}b | date: 2020-01-01 | type: feedback | pin: yes\nx\n"
            f"\n## The box runs Fedora 41.\nid: {long_id}c | date: 2020-01-01 | pin: yes\n"
        )
    con = index.connect()
    index.sweep(con)
    block, _ = search.pinned_block(con, store.GLOBAL)
    rows = index.pins(con, store.GLOBAL)
    more = search._detailed(con, [r[0] for r in rows])
    con.close()
    for cid, type_, _, claim in rows:
        line = next(x for x in block.splitlines() if x.startswith("- " + claim))
        assert cid in line or type_ == "feedback" and cid not in more
        assert len(line) + 1 <= search.pin_cost(claim, type_, cid in more, cid), line


def test_a_bare_pinned_rule_shows_no_id_but_every_fact_shows_its_id_to_supersede_it():
    add("--type", "feedback", "--topic", "rules", "--claim", "Never deploy on Fridays.", "--pin")
    add("--topic", "box", "--claim", "The build box runs Fedora 41.", "--pin")
    add(
        "--topic",
        "state",
        "--claim",
        "Prod is on release 4.2.",
        "--body",
        "Deployed by the night shift from tag r4.2.",
        "--pin",
    )
    con = index.connect()
    index.sweep(con)
    block, _ = search.pinned_block(con, store.GLOBAL)
    con.close()
    assert "- Never deploy on Fridays.\n" in block
    assert re.search(r"\n- The build box runs Fedora 41\. \(\d{4}-\d\d-\d\d, m-\w+\)\n", block)
    assert re.search(r"\n- Prod is on release 4\.2\. \(\d{4}-\d\d-\d\d, details: show m-\w+\)\n", block)


def test_a_short_form_and_its_long_form_find_each_other():
    add("--topic", "access", "--claim", "The prod box needs the VPN up.")
    add("--topic", "rules", "--claim", "Never touch the database during a release window.")
    add("--topic", "noise", "--claim", "The office printer is on the third floor.")
    con = index.connect()
    assert "prod box" in search.search(con, "production vpn", k=3, state=False, semantic=False)[0]["claim"]
    assert "database" in search.search(con, "db release", k=3, state=False, semantic=False)[0]["claim"]
    assert search._matched(["application", "production"], "We apply the product roadmap") == 0  # whole words only
    assert search._matched(["app", "prod", "perf"], "We apply the product roadmap and perform") == 0
    assert search._matched(["repos", "dbs", "message"], "The repo and the database feed the messaging queue") == 3
    add("--topic", "plans", "--claim", "The product roadmap review is on Monday.")
    found = [h["claim"] for h in search.search(con, "prod", k=3, state=False, semantic=False)]
    assert found == ["The prod box needs the VPN up."]  # not the roadmap: "production" stems to "product"
    assert search._matched(["application", "repository"], "the apps live in two repos") == 2


def test_an_index_from_before_pins_gets_its_pins_on_the_next_sweep():
    add("--claim", "Builds run on the blue runner.", "--pin")
    con = index.connect()
    con.executescript("alter table chunks drop column pinned")
    con.close()
    assert [r[3] for r in pinned()] == ["Builds run on the blue runner."]


def test_memory_md_fact_lines_import_as_dated_pinned_notes_once(tmp_path, capsys):
    src = tmp_path / "claude"
    src.mkdir()
    (src / "MEMORY.md").write_text(
        "# Index\n- [Deploys](deploys.md) - how deploys work\n\n## Current\n"
        "- 2026-12-23 Release 0.9 goes live 2026-12-30 from rc-0.9.\n- Prod has no ssh tunnel.\n\n"
        "## Rules\n- Never query prod while a release is running.\n",
        encoding="utf-8",
    )
    (src / "deploys.md").write_text("---\nname: deploys\n---\nDeploys run nightly.\n", encoding="utf-8")
    cli.main(["import", str(src), "--lane", "global"])
    assert "add --facts" in capsys.readouterr().out and pinned() == []
    cli.main(["import", str(src), "--lane", "global", "--facts"])
    cli.main(["import", str(src), "--lane", "global", "--facts"])
    rows = pinned()
    assert sorted(r[3] for r in rows) == [
        "2026-12-23 Release 0.9 goes live 2026-12-30 from rc-0.9.",
        "Never query prod while a release is running.",
        "Prod has no ssh tunnel.",
    ]
    assert rows[0][1] == "feedback" and rows[0][3].startswith("Never")
    assert next(r[2] for r in rows if "rc-0.9" in r[3]) == "2026-12-23"


def test_a_long_prompt_keeps_the_rare_word_that_finds_the_note():
    add("--topic", "ports", "--claim", "Zebra listens on port 5433.")
    for i in range(30):
        add("--topic", f"f{i}", "--claim", f"Scheduler worker handshake checksum attachment thumbnail note {i}.")
    paste = (
        "Traceback scheduler worker connection reset retrying handshake checksum mismatch attachment upload thumbnail"
        " renderer timeout websocket heartbeat serializer deprecated locale fallback engaged. Which port is zebra on?"
    )
    con = index.connect()
    index.sweep(con)
    assert "zebra" not in search.terms(paste)  # by length alone it falls out
    assert "zebra" in search.terms(paste, con=con)
    assert any("5433" in h["claim"] for h in search.search(con, paste, store.GLOBAL))
    con.close()


def test_recall_never_hides_a_note_for_looking_like_a_pinned_one():
    add("--claim", "Ticket ABC-456 is blocked by legal.", "--pin")
    add("--claim", "Ticket ABC-123 is blocked by legal.", "--no-supersede")
    start()
    text, _ = hook._prompt({"cwd": "C:/", "session_id": "s", "prompt": "is ticket ABC-123 blocked"})
    assert "ABC-123" in text and "ABC-456" not in text


def test_a_pin_cut_at_session_start_is_still_recalled(monkeypatch):
    monkeypatch.setattr(search, "PIN_CHARS", search._PIN_HEADS + 100)  # room for one
    os.makedirs(store.mem_root() + "/global", exist_ok=True)
    with open(store.mem_root() + "/global/p.md", "w", encoding="utf-8") as f:
        f.write(
            "---\ndescription: p\nmetadata:\n  type: project\n---\n"
            "\n## Zebra listens on port 6543 in staging.\nid: m-p1 | date: 2026-12-20 | pin: yes\nx\n"
            "\n## Heron listens on port 7000 in staging.\nid: m-p2 | date: 2026-12-19 | pin: yes\nx\n"
        )
    index.sweep()
    first = start().split("</mememo-pinned>")[0]
    assert "Zebra" in first and "Heron" not in first
    text, _ = hook._prompt({"cwd": "C:/", "session_id": "s", "prompt": "which port does heron listen on in staging"})
    assert "7000" in text


@pytest.mark.parametrize("cmd_len", [0, 400])
def test_session_start_stays_under_the_agents_10000_char_limit(monkeypatch, cmd_len):
    if cmd_len:  # a deep install path: the protocol repeats the command, and the capture notice adds it once more
        monkeypatch.setattr(search, "cli_command", lambda home=None: '"' + "x" * (cmd_len - 2) + '"')
    os.makedirs(store.mem_root() + "/global", exist_ok=True)
    with open(store.mem_root() + "/global/facts.md", "w", encoding="utf-8") as f:  # by hand: past the add budget
        f.write("---\ndescription: facts\nmetadata:\n  type: project\n---\n")
        for i in range(80):
            f.write(
                f"\n## Service {i} listens on port {7000 + i}{' and more' * 9}.\nid: m-{i:021x} | date: 2026-12-01 | pin: yes\n"
            )
    for i in range(300):
        add("--topic", f"filler{i}", "--claim", f"Filler note {i} about standups, boards and backlog {i}.")
    out = start()
    assert len(out) <= search.SESSION_CHARS
    assert len(out) + 210 + len(search.cli_command()) <= 10000  # with a capture notice


def test_with_a_long_install_path_pin_refuses_what_session_start_would_cut(monkeypatch, capsys):
    monkeypatch.setattr(search, "cli_command", lambda home=None: '"' + "x" * 398 + '"')
    assert search.pin_limit() < search.PIN_CHARS
    for i in range(60):
        add("--topic", f"fact{i}", "--claim", f"Service {i} listens on port {7000 + i}{' and more' * 9}.", "--pin")
    assert "not pinned" in capsys.readouterr().out
    out = start()
    assert "<mememo-pinned>" in out and "pinned notes not shown" not in out
    monkeypatch.setattr(search, "cli_command", lambda home=None: '"' + "x" * 1600 + '"')
    assert search.pin_limit() == 0 and "<mememo-pinned>" not in start()  # no room: no block, not a bare header


def test_status_lists_live_notes_that_differ_only_in_their_values(capsys):
    add("--claim", "Zebra listens on port 5433.", "--no-supersede")
    add("--claim", "Zebra listens on port 6543.", "--no-supersede")
    add("--claim", "Heron listens on port 7000.")
    add("--claim", "Ticket ABC-123 is blocked on review.", "--no-supersede")
    add("--claim", "Ticket ABC-456 is blocked on review.", "--no-supersede")
    capsys.readouterr()
    cli.main(["status"])
    out = capsys.readouterr().out
    assert (
        "possible conflicts: 1 pair(s)" in out
        and "5433" in out
        and "6543" in out
        and "7000" not in out
        and "ABC-" not in out
    )
    for a, b in [
        ("tag r4.2", "tag r4.3"),
        ("2.6.1-rc.2", "2.6.1"),
        ("1.2.3rc1", "1.2.4.dev0"),
        ("py3.12", "py3.13"),
        ("4.2-beta", "4.3-rc1"),
        ("1.2.3rc1", "1.2.4"),
        ("100mbps", "1gbps"),
    ]:
        assert search.shape(f"Prod runs {a}.") == search.shape(f"Prod runs {b}."), a
    assert search.shape("svc1 is up.") != search.shape("svc2 is up.")
    assert search.shape("Retry limit is -1.") == search.shape("Retry limit is 2.")
    assert search.shape("Release is 4.2.") == search.shape("Release is 5.")


def test_memory_md_import_keeps_list_items_whole_and_skips_code_and_comments(tmp_path):
    (tmp_path / "topic.md").write_text("x", encoding="utf-8")
    (tmp_path / "MEMORY.md").write_text(
        "# Project\n"
        "## Guardrails\n"
        "### Database\n"
        "- Never run migrations by hand\n"
        "  on the shared staging cluster.\n"
        "## State\n"
        "- 2027-01-15 release 0.9 goes live\n"
        "- 2026-13-45 is not a date but this line stays\n"
        "```\n"
        "rm -rf /srv/data/tmp\n"
        "```\n"
        "<!-- Old port 1111 is gone\n"
        "still a comment -->\n"
        "- [Topic](topic.md) - pointer\n"
        "  - nested under a pointer\n",
        encoding="utf-8",
    )
    facts = cli._memory_facts(str(tmp_path / "MEMORY.md"))
    claims = [c for _, _, c in facts]
    assert ("feedback", "Never run migrations by hand on the shared staging cluster.") in [(t, c) for t, _, c in facts]
    assert not any("rm -rf" in c or "1111" in c or "pointer" in c for c in claims)
    future = next(d for _, d, c in facts if "0.9" in c)
    assert future <= time.strftime("%Y-%m-%d")  # a deadline is not the day it was written
    assert any("2026-13-45" in c for c in claims)
    cli.main(["import", str(tmp_path), "--facts"])  # an invalid date never stops the import


def test_pinned_notes_shown_at_session_start_take_no_recall_place():
    for i in range(8):
        add("--claim", f"Kestrel shard {chr(97 + i)} keeps backups in the vault.", "--pin", "--no-supersede")
    add("--claim", "Kestrel restores need the vault key from the owner.", "--no-supersede")
    start()
    text, _ = hook._prompt(
        {"cwd": "C:/", "session_id": "s", "prompt": "how do kestrel vault backups and restores work"}
    )
    assert "restores need the vault key" in text and "shard a" not in text


def test_memory_md_import_round_two_cases(tmp_path, monkeypatch):
    (tmp_path / "MEMORY.md").write_text(
        "## State\n"
        "- 2026-02-30 billing moved to the new ledger\n"
        "- The deploy bot posts in the release channel\n"
        "and tags the on-call engineer.\n"
        "DB: Postgres 16 on port 5433\n"
        "2026-12-10 shipped release 2.5\n"
        "Look at ```x``` inline, not a fence\n"
        "````\n"
        "```\n"
        "kubectl delete ns staging\n"
        "```\n"
        "````\n"
        "## Rules\n"
        "- Always ask before touching billing\n",
        encoding="utf-8",
    )
    facts = cli._memory_facts(str(tmp_path / "MEMORY.md"))
    claims = [c for _, _, c in facts]
    assert "The deploy bot posts in the release channel and tags the on-call engineer." in claims
    assert not any("kubectl" in c for c in claims)
    assert "DB: Postgres 16 on port 5433" in claims and "2026-12-10 shipped release 2.5" in claims
    monkeypatch.setattr(search, "PIN_CHARS", search._PIN_HEADS + 60)  # room for one: the rule, though it comes last
    cli.main(["import", str(tmp_path), "--facts"])
    assert [c for _, _, _, c in pinned()] == ["Always ask before touching billing"]


def test_many_shown_pins_never_crowd_out_an_unpinned_answer():
    for i in range(70):
        add("--claim", f"Osprey node {i} mirrors the archive nightly.", "--pin", "--no-supersede")
    add("--claim", "Osprey archive restores need ticket approval.", "--no-supersede")
    start()
    text, _ = hook._prompt({"cwd": "C:/", "session_id": "s", "prompt": "osprey archive nightly restores"})
    assert "ticket approval" in text


def test_a_pin_with_a_body_still_tells_the_prompt_that_pins_apply():
    add(
        "--type",
        "feedback",
        "--topic",
        "rules",
        "--claim",
        "Never deploy on Friday.",
        "--body",
        "Ops asked: weekend pages.",
        "--pin",
    )
    start()
    text, _ = hook._prompt({"cwd": "C:/", "session_id": "s", "prompt": "can we ship the quokka build today"})
    assert "pinned notes from session start still apply" in text


def test_review_fixes_undo_link_lines_and_links(tmp_path):
    add("--claim", "Release 1.2 is current.", "--pin", "--keys", "release, current")
    add("--claim", "Release 1.3 is current.", "--keys", "release, current")  # same slot: takes the pin
    new = pinned()[0][0]
    con = index.connect()
    old_id = con.execute("select card_id from chunks where claim like 'Release 1.2%'").fetchone()[0]
    con.close()
    cli.main(["supersede", "--undo", new, old_id])
    assert len(pinned()) == 2  # pins are the user's to drop; the command says which
    for name in ("feedback_shell.md", "ops notes.md", "shell.md", "policy.md"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    (tmp_path / "MEMORY.md").write_text(
        "- [Shell: cmd](feedback_shell.md) \u2014 user runs cmd\n"
        '- [Ops](<ops notes.md#pager> "Ops") - pager\n'
        "- [Shell](shell.md), [Deploy](deploy.md)\n"
        "- [Policy](policy.md) must be followed\nwhen deploying on fridays\n"  # its file is imported, wrap and all
        "- [Runbook](https://wiki.example/deploy.md) must run before every deploy\n"  # nothing else brings it in
        "- [Missing](gone.md) - still a fact\n",
        encoding="utf-8",
    )
    claims = [c for _, _, c in cli._memory_facts(str(tmp_path / "MEMORY.md"))]
    assert claims == [
        "[Runbook](https://wiki.example/deploy.md) must run before every deploy",
        "[Missing](gone.md) - still a fact",
    ]


def test_an_index_line_points_at_a_topic_file_however_its_link_is_written(tmp_path, capsys):
    src = tmp_path / "claude"
    src.mkdir()
    (src / "deploy notes.md").write_text("how we ship", encoding="utf-8")
    (src / "Topic.md").write_text("x", encoding="utf-8")
    (src / "policy.md").write_text("new policy", encoding="utf-8")
    (src / "MEMORY.md").write_text(
        "- [Deploy](deploy%20notes.md) - how we ship\n- [Topic](./topic.md) - x\n- [Policy](policy.md) must be followed\n"
        "- Staging lives on port 7000\n",
        encoding="utf-8",
    )
    lane = store.mem_root() + "/global"
    os.makedirs(lane, exist_ok=True)
    with open(lane + "/policy.md", "w", encoding="utf-8") as f:
        f.write("old policy")  # kept: import names it to merge by hand; its index line stays a pointer
    for _ in range(2):  # idempotent
        cli.main(["import", str(src), "--facts", "--lane", "global"])
        assert "differs" in capsys.readouterr().out
    assert [c for _, _, _, c in pinned()] == ["Staging lives on port 7000"]  # once, after two imports


def _prose(name, text):
    path = os.path.join(store.mem_root(), "global", name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    con = index.connect()
    index.sweep(con)
    return con


def test_recall_shows_the_matching_line_of_another_section_of_a_shown_note():
    con = _prose(
        "heron.md",
        "---\ndescription: Heron billing service\n---\n## Overview\nHeron billing runs nightly invoices for every"
        " tenant.\n\n## Retries\nWebhook retries: 5 attempts, then the job parks in the dead letter queue.\n"
        "Unrelated line about the office printer and its toner.\nInvoices for the billing desk go out monthly.\n",
    )
    hits = [h for h in search.search(con, "heron billing nightly invoices", semantic=False) if "Overview" in h["claim"]]
    assert hits  # search picked the overview; the answer sits in another section
    search.focus(con, hits, "heron billing webhook retries")
    con.close()
    block = search.recall_block(hits[:1])
    assert "  > Webhook retries: 5 attempts" in block
    assert "printer" not in block  # matches no asked word
    assert "go out monthly" not in block  # one asked word reads as an answer and stops the lookup
    assert search.FOCUS_NOTE in block.splitlines()[1]
    assert search.FOCUS_NOTE not in search.recall_block([{**hits[0], "focus": []}])


def test_two_sections_of_one_note_never_repeat_a_focus_line():
    con = _prose(
        "osprey.md",
        "---\ndescription: Osprey archive\n---\n## A\nOsprey archive restores run on Sunday.\n\n## B\nOsprey"
        " archive restores keep 30 days.\n\n## C\nOsprey archive restores need a ticket approved by ops.\n",
    )
    hits = search.search(con, "osprey archive restores", semantic=False)
    assert len(hits) >= 2
    search.focus(con, hits, "osprey archive restores")
    con.close()
    block = search.recall_block(hits)
    for line in ("run on Sunday", "keep 30 days", "need a ticket approved by ops"):
        assert block.count(line) <= 1  # a body shown under one hit is no focus line of another


def test_a_focus_line_from_a_section_of_another_date_carries_its_own_date():
    con = _prose(
        "kestrel.md",
        "---\ndescription: Kestrel API\n---\n## 2025-01-10 Launch\nKestrel API version 1.0 went live.\n\n"
        "## 2026-12-01 Upgrade\nKestrel API now serves every tenant from the new cluster.\n",
    )
    hits = [h for h in search.search(con, "kestrel api tenant cluster", semantic=False) if "Upgrade" in h["claim"]]
    search.focus(con, hits, "kestrel api version")
    con.close()
    block = search.recall_block(hits[:1])
    assert "  > (2025-01-10) Kestrel API version 1.0 went live." in block


def test_focus_lines_keep_the_block_within_the_limit_the_hook_gives():
    con = _prose(
        "plover.md",
        "---\ndescription: Plover queue\n---\n"
        + "".join(f"## S{i}\nPlover queue worker {i} drains the retry backlog every hour.\n\n" for i in range(40)),
    )
    hits = search.search(con, "plover queue retry backlog worker", semantic=False)
    search.focus(con, hits, "plover queue retry backlog worker")
    con.close()
    whole = search.recall_block(hits)
    assert "  > " in whole
    short = search.recall_block(hits, limit=len(whole) - 200)
    assert len(short) <= len(whole) - 200


def test_an_index_line_listing_topic_files_under_a_label_is_not_a_fact(tmp_path):
    for name in ("rates.md", "refunds.md", "deploy.md"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    (tmp_path / "MEMORY.md").write_text(
        "- **Billing** \u2014 [Rates](rates.md), [Refunds](refunds.md)\n"
        "- **Deploys**: [steps](deploy.md)\n"
        "- Never run [deploy](deploy.md) in production.\n"
        "- Use pnpm, not npm: [setup](deploy.md)\n"
        "- Never deploy on Fridays - [why](deploy.md)\n"
        "- **Deploys**: [runbook](deploy.md) must never run on Fridays.\n"
        "- **Use pnpm, never npm** \u2014 [why](deploy.md)\n"
        "- **Never** [deploy](deploy.md) on Fridays without approval\n"
        "- **Never** run **deploy** [runbook](deploy.md)\n"
        "- **Never force-push** - [why](deploy.md)\n"
        "- **Use pnpm** - [why](deploy.md)\n"
        "- **Don\u2019t deploy** - [why](deploy.md)\n"
        "- **Deploys** go through the release train every Tuesday after QA signs off, see [steps](deploy.md)\n"
        "- **Billing** \u2014 [Rates](rates.md) and [Wiki](https://wiki.example/billing)\n",
        encoding="utf-8",
    )
    claims = [c for _, _, c in cli._memory_facts(str(tmp_path / "MEMORY.md"))]
    assert claims == [
        "Never run [deploy](deploy.md) in production.",  # a short rule, not a label and its links
        "Use pnpm, not npm: [setup](deploy.md)",
        "Never deploy on Fridays - [why](deploy.md)",
        "**Deploys**: [runbook](deploy.md) must never run on Fridays.",
        "**Use pnpm, never npm** \u2014 [why](deploy.md)",
        "**Never** [deploy](deploy.md) on Fridays without approval",
        "**Never** run **deploy** [runbook](deploy.md)",
        "**Never force-push** - [why](deploy.md)",
        "**Use pnpm** - [why](deploy.md)",
        "**Don\u2019t deploy** - [why](deploy.md)",
        "**Deploys** go through the release train every Tuesday after QA signs off, see [steps](deploy.md)",
        "**Billing** \u2014 [Rates](rates.md) and [Wiki](https://wiki.example/billing)",  # a link import brings nothing for
    ]


def test_a_long_card_body_shown_in_full_is_not_repeated_as_a_focus_line():
    body = "Gannet deploys need the change ticket, the runbook link and an approver from ops; " * 6
    add("--topic", "gannet", "--claim", "Gannet deploy checklist.", "--body", body.strip())
    con = index.connect()
    index.sweep(con)
    hits = search.search(con, "gannet deploys change ticket approver", semantic=False)
    search.focus(con, hits, "gannet deploys change ticket approver")
    con.close()
    block = search.recall_block(hits)
    assert body.strip()[:200] in block and "  > " not in block


def test_a_focus_line_said_again_later_carries_its_newest_date():
    con = _prose(
        "tern.md",
        "---\ndescription: Tern hosting\n---\n## 2025-01-05 A\nTern hosting region is east for every tenant.\n\n"
        "## 2026-06-05 B\nTern hosting region is west for every tenant.\n\n"
        "## 2026-12-05 C\nTern hosting region is east for every tenant.\n\n## 2026-12-06 D\nTern billing is monthly.\n",
    )
    hits = [h for h in search.search(con, "tern billing monthly", semantic=False) if h["claim"].endswith(" D")]
    search.focus(con, hits, "tern hosting region tenant")
    con.close()
    block = search.recall_block(hits[:1])
    assert "(2026-12-05) Tern hosting region is east" in block and "(2025-01-05)" not in block


def test_rules_heading_keeps_a_labelled_rule_with_a_link(tmp_path):
    (tmp_path / "deploy.md").write_text("x", encoding="utf-8")
    (tmp_path / "MEMORY.md").write_text("## Rules\n- **Deploys**: [runbook](deploy.md)\n", encoding="utf-8")
    assert [c for _, _, c in cli._memory_facts(str(tmp_path / "MEMORY.md"))] == ["**Deploys**: [runbook](deploy.md)"]


def test_a_one_word_prompt_gets_no_focus_lines():
    con = _prose(
        "auk.md", "---\ndescription: Auk\n---\n## A\nAuk runs the nightly export job.\n\n## B\nAuk owns billing.\n"
    )
    hits = search.search(con, "auk?", semantic=False)
    search.focus(con, hits, "auk?")
    con.close()
    assert "  > " not in search.recall_block(hits)


def test_an_unclosed_bold_word_never_stalls_the_import(tmp_path):
    (tmp_path / "MEMORY.md").write_text("- **" + "a" * 5000 + " [x](x.md)\n", encoding="utf-8")
    (tmp_path / "x.md").write_text("x", encoding="utf-8")
    t = time.time()
    cli._memory_facts(str(tmp_path / "MEMORY.md"))
    assert time.time() - t < 10  # catastrophic backtracking took minutes


def test_focus_reads_the_newest_sections_of_a_long_note(monkeypatch):
    monkeypatch.setattr(search, "FOCUS_ROWS", 3)
    con = _prose(
        "skua.md",
        "---\ndescription: Skua\n---\n"
        + "".join(f"## S{i}\nSkua filler entry {i} about lunch.\n\n" for i in range(6))
        + "## Last\nSkua deploys need the release ticket.\n",
    )
    hits = [h for h in search.search(con, "skua filler lunch", semantic=False)][:1]
    search.focus(con, hits, "skua deploys release ticket")
    con.close()
    assert any("release ticket" in x for x, _ in hits[0]["focus"])


def test_a_label_and_link_followed_by_a_fact_is_kept(tmp_path):
    for name in ("db.md", "deploy.md", "steps.md"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    (tmp_path / "MEMORY.md").write_text(
        "- **Prod DB**: [db](db.md) is read-only\n- **Staging**: [deploy](deploy.md) port 7000\n"
        "- **Deploys** - [runbook](deploy.md) and [steps](steps.md)\n",
        encoding="utf-8",
    )
    claims = [c for _, _, c in cli._memory_facts(str(tmp_path / "MEMORY.md"))]
    assert claims == ["**Prod DB**: [db](db.md) is read-only", "**Staging**: [deploy](deploy.md) port 7000"]


def test_focus_keeps_the_newest_dated_section_when_it_comes_first(monkeypatch):
    monkeypatch.setattr(search, "FOCUS_ROWS", 3)
    con = _prose(
        "murre.md",
        "---\ndescription: Murre\n---\n## 2026-12-30 Latest\nMurre deploys need the release ticket.\n\n"
        + "".join(f"## 2025-0{i + 1}-01 Old {i}\nMurre filler entry {i} about lunch.\n\n" for i in range(6)),
    )
    hits = search.search(con, "murre filler lunch", semantic=False)[:1]
    search.focus(con, hits, "murre deploys release ticket")
    con.close()
    assert any("release ticket" in x for x, _ in hits[0]["focus"])
