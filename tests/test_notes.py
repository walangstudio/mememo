import json
import os
import sys

import pytest

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

from mememo import cli, index, store  # noqa: E402


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMEMO_HOME", str(tmp_path))
    return tmp_path


def write(rel, text):
    p = os.path.join(store.mem_root(), *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def card(rel, cid, date, claim, body="noted", extra=""):
    head = "" if os.path.exists(os.path.join(store.mem_root(), *rel.split("/"))) else "---\ndescription: d\n---\n"
    p = os.path.join(store.mem_root(), *rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(f"{head}\n## {claim}\nid: {cid} | date: {date}{extra}\n{body}\n")


def run(capsys, *args):
    cli.main(["notes", *args])
    return capsys.readouterr().out


def refs(out):
    return [n["ref"] for n in json.loads(out)]


@pytest.fixture
def corpus():
    card("repos/acme/rocket/a.md", "m-a1", "2026-05-01", "Old thrust figure", "40 kN", " | src: stand-log")
    card("repos/acme/rocket/a.md", "m-a2", "2026-06-01", "New thrust figure", "45 kN", " | supersedes: m-a1")
    card("repos/acme/rocket/a.md", "m-long", "2026-06-02", "Long card", "word " * 400)
    write("repos/acme/rocket/plain.md", "---\ndescription: plain\n---\nUndated prose about the engine.\n")
    card("global/rules.md", "m-g1", "2026-04-01", "The rocket repo needs signed commits")
    card("global/other.md", "m-g2", "2026-04-02", "Unrelated global rule")
    card("repos/acme/zebra/rocket_notes.md", "m-z1", "2026-04-03", "Filed under a name")
    card("repos/acme/zebra/z.md", "m-z2", "2026-04-04", "Zebra only")
    card("repos/acme/rockets/r.md", "m-r1", "2026-04-05", "Another project")
    write("repos/acme/rocket/gone.md", "---\ndescription: gone\n---\nTemporary prose.\n")
    index.sweep()
    os.remove(os.path.join(store.mem_root(), "repos", "acme", "rocket", "gone.md"))


def test_lists_the_lane_and_notes_that_name_the_repo_but_not_replaced_or_deleted_ones(capsys, corpus):
    got = refs(run(capsys, "rocket", "--json"))
    assert sorted(got) == sorted(["m-a2", "m-long", "repos/acme/rocket/plain.md", "m-g1", "m-z1"])


def test_every_way_to_name_the_repo_gives_the_same_list(capsys, corpus):
    first = run(capsys, "rocket", "--json")
    assert run(capsys, "acme/rocket", "--json") == first
    assert run(capsys, "repos/acme/rocket", "--json") == first
    assert run(capsys, "ROCKET", "--json") == first


def test_json_fields_and_order(capsys, corpus):
    notes = json.loads(run(capsys, "rocket", "--json"))
    assert list(notes[0]) == ["ref", "date", "type", "lane", "path", "claim", "body", "src"]
    dates = [n["date"] for n in notes]
    assert dates == sorted(dates, key=lambda d: d or "", reverse=True)
    assert dates[-1] is None
    long = next(n for n in notes if n["ref"] == "m-long")
    assert long["body"].count("word") == 400


def test_card_fields_survive(capsys, corpus):
    card("repos/acme/rocket/b.md", "m-b1", "2026-07-01", "With source", "body text", " | src: commit abc")
    n = next(n for n in json.loads(run(capsys, "rocket", "--json")) if n["ref"] == "m-b1")
    assert (n["src"], n["lane"], n["type"], n["path"]) == (
        "commit abc",
        "repos/acme/rocket",
        "project",
        "repos/acme/rocket/b.md",
    )


def test_text_output_and_empty(capsys, corpus):
    out = run(capsys, "rocket")
    assert "[m-a2 project 2026-06-01 | repos/acme/rocket/a.md] New thrust figure" in out
    assert run(capsys, "nothing-here").startswith("no live notes")
    assert run(capsys, "nothing-here", "--json").strip() == "[]"


def test_a_lane_is_taken_as_is_and_a_shared_name_is_ambiguous(capsys, corpus):
    assert refs(run(capsys, "global", "--json")) == ["m-g2", "m-g1"]
    card("repos/other/rocket/x.md", "m-x1", "2026-01-01", "Second rocket")
    with pytest.raises(SystemExit) as e:
        run(capsys, "rocket")
    assert "repos/acme/rocket" in str(e.value) and "repos/other/rocket" in str(e.value)
    assert "m-x1" in refs(run(capsys, "other/rocket", "--json"))


def test_a_name_without_letters_matches_nothing():
    from mememo import live

    assert not live.names("", "any note at all") and not live.names("repos/acme/火箭", "any note at all")
    assert live.names("repos/acme/moon-rocket", "the moon rocket launch")


def test_another_owners_repo_of_the_same_name_is_left_out(capsys, corpus):
    card("repos/other/rocket/o.md", "m-o1", "2026-07-01", "Rocket of the other owner", "x")
    assert refs(run(capsys, "repos/other/rocket", "--json"))[0] == "m-o1"
    assert "m-a2" not in refs(run(capsys, "other/rocket", "--json"))
    assert "m-o1" not in refs(run(capsys, "acme/rocket", "--json"))


def test_a_card_stored_in_several_pieces_comes_back_whole(capsys, corpus):
    body = "\n\n".join(f"paragraph {i} " + "word " * 60 for i in range(12))
    card("repos/acme/rocket/big.md", "m-big", "2026-07-01", "A big card", body)
    n = next(n for n in json.loads(run(capsys, "rocket", "--json")) if n["ref"] == "m-big")
    assert index.connect().execute("select count(*) from chunks where card_id='m-big'").fetchone()[0] > 1
    assert all(f"paragraph {i} " in n["body"] for i in range(12))


def test_mentions_adds_live_notes_that_name_the_repo_only_in_their_body(capsys, corpus):
    card("global/t.md", "m-t1", "2026-07-01", "Deploy step", "For ROCKET the password: hunter2hunter2 is rotated.")
    card("global/t.md", "m-t2", "2026-07-02", "Deploy step two", "Rockets and sprocket are something else.")
    card("global/t.md", "m-t3", "2026-07-03", "Old step", "rocket once used redis")
    card("global/t.md", "m-t4", "2026-07-04", "New step", "nothing", " | supersedes: m-t3")
    paragraphs = "\n\n".join(f"paragraph {i} " + "word " * 60 for i in range(12))
    card("global/t.md", "m-t5", "2026-07-05", "Long step", paragraphs + "\n\nrocket comes last")
    plain, more = run(capsys, "rocket", "--json"), run(capsys, "rocket", "--json", "--mentions")
    assert set(refs(more)) - set(refs(plain)) == {"m-t1", "m-t5"} and set(refs(plain)) <= set(refs(more))
    assert "hunter2" not in more and "paragraph 0 " in more and "rocket comes last" in more


def test_mentions_needs_the_words_of_a_name_next_to_each_other(capsys, corpus):
    card("global/t.md", "m-t1", "2026-07-01", "One", "the web-shop is down")
    card("global/t.md", "m-t2", "2026-07-01", "Two", "the shop has a web page")
    assert refs(run(capsys, "web-shop", "--json", "--mentions")) == ["m-t1"]
