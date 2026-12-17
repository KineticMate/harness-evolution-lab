"""Offline regression checks for the BFCL pilot."""

import pytest

from scripts.bfcl_cases import WHEEL, cases, grade
from scripts.bfcl_live import evaluate
from scripts.bfcl_report import paired


def test_paired_compares_the_same_cases():
    assert paired({"a": False, "b": True}, {"b": True, "a": True}) == (1, 0, 1, 1)
    with pytest.raises(ValueError):
        paired({"a": True}, {"b": True})


def test_missing_response_is_not_abstention():
    task = {"category": "irrelevance"}
    assert evaluate(task, {"status": "incomplete", "calls": []}) == "incomplete"
    assert grade(task, []) == "ok"
    assert grade(task, [("fn", {})]) == "irrelevant_call"


@pytest.mark.skipif(not WHEEL.exists(), reason="requires pinned BFCL data")
def test_reference_answers_and_disjoint_tools():
    def first(value):
        if isinstance(value, dict):
            return {k: first(v[0]) for k, v in value.items() if v[0] != ""}
        if isinstance(value, list):
            return [first(v) for v in value]
        return value

    split = cases()
    assert len(split["dev"]) == 16 and len(split["test"]) == 100
    seen = set()
    for task in split["dev"] + split["test"]:
        names = {f["name"].lower().replace(".", "_") for f in task["function"]}
        assert not names & seen
        seen.update(names)
        calls = [(n.replace(".", "_"), first(a)) for t in task["truth"] for n, a in t.items()]
        assert grade(task, calls) == "ok"
        if calls:
            assert grade(task, []) == "no_call"
            assert grade(task, [("not_a_real_tool", {})]) == "invalid_call"
