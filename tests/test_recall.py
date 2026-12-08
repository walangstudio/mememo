import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bench"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import recall  # noqa: E402

from mememo import search  # noqa: E402

# Keyword results on the invented corpus at 2.2.0 plus the stem fix. Raise a floor when recall improves; never lower one.
FLOORS = {"exact": (15, 15), "latest": (6, 7)}
CEILINGS = {"missing": 2, "unrelated": 0, "superseded": 0}  # unwanted answers; a superseded note must never come back


@pytest.fixture(scope="module")
def result():
    return recall.run()[0]


@pytest.mark.parametrize("group", FLOORS)
def test_recall_floor(result, group):
    g = result[group]
    assert g["hit1"] >= FLOORS[group][0] and g["hit5"] >= FLOORS[group][1], g["misses"]


@pytest.mark.parametrize("group", CEILINGS)
def test_nothing_unwanted_comes_back(result, group):
    assert result[group]["false"] <= CEILINGS[group], result[group]["misses"]


def test_every_group_is_measured(result):
    assert {g: result[g]["n"] for g in result} == {
        "exact": 15,
        "reworded": 11,
        "latest": 8,
        "missing": 6,
        "unrelated": 8,
        "superseded": 7,
    }


def test_ing_form_matches_the_stem_the_index_matches():
    assert search._matched(["sampling"], "Telemetry stream samples at 500 Hz") == 1
