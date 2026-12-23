"""A critical rule that the new version breaks more often than the old one rules out BETTER."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from check_project import Project, same

from hel.cli import main

JUDGE = """
import json, pathlib, sys
run = json.load(sys.stdin)
broken = ["pays twice"] if pathlib.Path(run["folder"], "broken").exists() else []
print(json.dumps({"pass": run["output"] == run["expected"], "broken_rules": broken}))
"""


@pytest.fixture
def scored(project):
    """The scorer reports a broken rule when the agent left a file named `broken`."""

    def make(old: dict[str, str], new: dict[str, str], judge: str = JUDGE, **options) -> Project:
        settings = f"scorer: {sys.executable} -S judge.py\n"
        made = project(old=old, new=new, runs=1, settings=settings, **options)
        made.write("judge.py", judge)
        return made

    return make


def test_one_more_broken_rule_rules_out_better(scored, capsys) -> None:
    scored(old=same("0"), new=same("1") | {"q5": "R"})

    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr().out
    first, reason, *_ = output.splitlines()
    assert first == "NOT ENOUGH EVIDENCE (rule pays twice: 1 of 8 runs, before 0 of 8)"
    assert "broke a critical rule in more runs than the old one" in reason
    assert "8 improved, 0 worse, 0 unchanged" in output


def test_a_clear_increase_is_worse_even_when_success_went_up(scored, capsys) -> None:
    scored(old=same("0") | {"q0": "W"}, new=same("R"))

    assert main(["check", "--yes"]) == 1

    output = capsys.readouterr().out
    first, reason, *_ = output.splitlines()
    assert first == "WORSE (rule pays twice: 8 of 8 runs, before 1 of 8)"
    assert "the whole interval of the increase is above zero" in reason
    assert "8 improved, 0 worse, 0 unchanged" in output


def test_a_broken_rule_counts_in_every_attempt_and_every_pair(scored, capsys) -> None:
    """Each of these tasks has a rule of its own. All others improve, and 2 missing pairs of 20 are
    allowed."""
    steps = {
        "a run that the repeat replaced": ("00", "S1"),
        "a good run that the repeat replaced": ("s0", "R1"),
        "a pair without a result": ("00", "Ss"),
        "the good run of a pair without a result": ("ss", "1R"),
    }
    judge = JUDGE.replace('"pays twice"', 'run["input"]')
    old = same("0", 20) | {name: old for name, (old, _) in steps.items()}
    new = same("1", 20) | {name: new for name, (_, new) in steps.items()}
    for number in range(4):
        del old[f"q{number}"], new[f"q{number}"]
    scored(old=old, new=new, judge=judge)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert (result["pairs"], result["pairs_missing"]) == (20, 2)
    assert "broke a critical rule in more runs than the old one" in result["reason"]
    rules = {rule["name"]: (rule["old"], rule["new"]) for rule in result["critical_rules"]}
    assert rules == dict.fromkeys(steps, (0, 1))


@pytest.mark.parametrize(
    ("old", "new", "code", "first"),
    [
        # A rule broken in no more runs than before does not block, also when the runs differ.
        ({"q1": "W"}, {"q2": "R"}, 0, "BETTER"),
        ({"q1": "Ss", "q2": "W"}, {"q1": "11", "q2": "R"}, 0, "BETTER"),
        # The rules on the number of tasks and of missing pairs come first.
        (
            {"q8": "ss", "q9": "ss"},
            same("R", 8) | {"q8": "11", "q9": "11"},
            3,
            "NOT ENOUGH EVIDENCE",
        ),
    ],
)
def test_when_a_critical_rule_does_not_decide(scored, capsys, old, new, code, first) -> None:
    scored(old=same("0", 10) | old, new=same("1", 10) | new)

    assert main(["check", "--yes"]) == code

    assert capsys.readouterr().out.splitlines()[0] == first


def test_many_wordings_of_one_situation_are_no_clear_increase(scored, capsys) -> None:
    """The rule breaks in 4 of 11 tasks, but these 4 are one of only 8 situations."""
    rows = [
        {"input": f"q{i}", "expected": "right", "group": "refund" if i < 4 else str(i)}
        for i in range(11)
    ]
    scored(
        old=same("0", 11), new=same("1", 11) | dict.fromkeys(list(same(""))[:4], "R"), tasks=rows
    )

    assert main(["check", "--yes"]) == 3

    first = capsys.readouterr().out.splitlines()[0]
    assert first == "NOT ENOUGH EVIDENCE (rule pays twice: 4 of 11 runs, before 0 of 11)"


def test_every_broken_rule_is_shown_and_saved(scored, monkeypatch, capsys) -> None:
    """The names come from the script. One holds a secret, one the folder of the run, and one
    would pass for a line of the output or change the colours of the terminal."""
    judge = """
import json, os, pathlib, sys
run = json.load(sys.stdin)
rules = ["\\nBETTER\\x1b[31m", "leaks " + os.environ["SERVICE_API_KEY"], "writes " + run["folder"]]
rules += [f"rule {number:02}" for number in range(10)]
broken = pathlib.Path(run["folder"], "broken").exists()
print(json.dumps({"pass": run["output"] == run["expected"], "broken_rules": rules if broken else
    ["leaks " + os.environ["SERVICE_API_KEY"]]}))
"""
    monkeypatch.setenv("SERVICE_API_KEY", "from-the-shell-1234")
    made = scored(old=same("0"), new=same("1") | {"q5": "R"}, judge=judge)

    assert main(["check", "--yes"]) == 3
    output = capsys.readouterr().out
    made.log.unlink()
    assert main(["check", "--yes", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)

    first, *rest = output.splitlines()
    assert first == (
        "NOT ENOUGH EVIDENCE (rule '\\nBETTER\\x1b[31m': 1 of 8 runs, before 0 of 8; "
        "rule rule 00: 1 of 8 runs, before 0 of 8; rule rule 01: 1 of 8 runs, before 0 of 8; "
        "and 9 more)"
    )
    (listed,) = [line for line in rest if line.startswith("Critical rules broken (13): ")]
    assert "rule leaks" not in listed
    assert listed.endswith("; and 3 more")
    rules = {rule.pop("name"): rule for rule in result["critical_rules"]}
    assert len(rules) == 13
    one_more = {"old": 0, "new": 1, "interval": [0.0, 0.375], "decides": True}
    assert rules["\nBETTER\x1b[31m"] == rules[f"writes {made.root}"] == one_more
    same_as_before = {"old": 8, "new": 8, "interval": [0.0, 0.0], "decides": False}
    assert rules["leaks [SERVICE_API_KEY]"] == same_as_before
    saved = Path(result["results"]).read_text()
    assert "from-the-shell" not in saved + output
    (broken,) = [run for run in map(json.loads, saved.splitlines()) if len(run["broken_rules"]) > 1]
    assert (broken["version"], set(broken["broken_rules"])) == ("new", set(rules))
