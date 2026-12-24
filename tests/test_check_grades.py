"""The user's scorer can say that it has no grade for an answer."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from check_project import Project, same

from hel.cli import main

NO_GRADE = '{"pass": null}'
RULE = '{"pass": null, "broken_rules": ["pays twice"]}'

# What a run prints and how the scorer judges it. The two spellings of "=" are one JSON value.
STEPS = {
    "1": ("right", "right", '{"pass": true}'),
    "0": ("wrong", "wrong", '{"pass": false}'),
    "?": ("the old text", "the new text", NO_GRADE),
    "=": ({"price": 5, "text": "same"}, {"text": " same", "price": 5.0}, NO_GRADE),
    "!": ("the old text", "the new text", RULE),
}
FAILURES = {"c": "exit 1", "s": "exit 75"}

# The agent leaves the grade in the folder of its run. A failed run has none, and the scorer then
# says that it has no grade either.
SCORER = f"""
folder=$(sed 's/.*"folder": "\\([^"]*\\)".*/\\1/')
cat "$folder/grade" 2>/dev/null || echo '{NO_GRADE}'
"""


def agent(version: str, steps: str) -> str:
    """A shell script, because it starts faster than Python."""
    cases = []
    for number, step in enumerate(steps):
        action = FAILURES.get(step)
        if action is None:
            old, new, grade = STEPS[step]
            answer = json.dumps({"output": old if version == "old" else new})
            action = f"echo '{grade}' > grade; echo '{answer}'"
        cases.append(f"q{number}) {action};;\n")
    return f"case $(cut -d'\"' -f4) in\n{''.join(cases)}esac\n"


@pytest.fixture
def graded(project):
    """One character per task says what each version does with it."""

    def make(old: str, new: str) -> Project:
        settings = "agent: sh agent.sh\nscorer: sh judge.sh\ntasks: tasks.jsonl\nruns: 1\n"
        made = project(old=same("", len(old)), new=same("", len(old)), runs=1)
        made.write("hel.yaml", settings)
        made.write("judge.sh", SCORER)
        made.write("agent.sh", agent("old", old))
        made.commit()
        made.write("agent.sh", agent("new", new))
        return made

    return make


def test_wrong_answers_that_lose_their_grade_are_no_gain(graded, capsys) -> None:
    graded(old="0000000000", new="0000000???")

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert [result["old"][name] for name in ("correct", "runs", "without_grade")] == [0, 10, 0]
    assert [result["new"][name] for name in ("correct", "runs", "without_grade")] == [0, 7, 3]
    saved = [json.loads(line) for line in Path(result["results"]).read_text().splitlines()]
    grades = [run["passed"] for run in saved if run["version"] == "new"]
    assert (grades.count(None), grades.count(False)) == (3, 7)


def test_tasks_with_the_same_answer_need_no_grade(graded, capsys) -> None:
    """The author graded 6 of 18 tasks. Both versions answer all others in the same way."""
    graded(old="000000============", new="111111============")

    assert main(["check", "--yes"]) == 0

    output = capsys.readouterr().out
    assert output.splitlines()[0] == "BETTER"
    assert "+33.3 percentage points" in output
    assert "Tasks: 6 improved, 0 worse, 12 unchanged." in output
    assert "The old version: 0 of 6 runs with a grade correct, 12 runs without a grade;" in output
    assert "The new version: 6 of 6 runs with a grade correct, 12 runs without a grade;" in output
    assert "In 12 of 18 pairs of runs both answers are the same and have no grade." in output
    assert "without a result" not in output
    assert "to grade" not in output


def to_grade(result: dict) -> list[str]:
    names = {task["id"]: task["input"] for task in result["tasks"]}
    return [names[task] for task in result["tasks_to_grade"]]


NOT_ENOUGH = "NOT ENOUGH EVIDENCE"


@pytest.mark.parametrize(
    ("old", "new", "without", "in_favour", "against"),
    [
        # The new answer is correct. The old one could have been correct too.
        ("000111111?", "1111111111", NOT_ENOUGH, "BETTER", NOT_ENOUGH),
        # The old answer is correct. The new one could be wrong, or as good as the old one.
        ("0000111111", "111111111?", "BETTER", "BETTER", NOT_ENOUGH),
        ("1111000000", "000000000?", "WORSE", NOT_ENOUGH, "WORSE"),
    ],
)
def test_one_missing_grade_in_10_pairs_can_change_the_verdict(
    graded, capsys, old, new, without, in_favour, against
) -> None:
    graded(old=old, new=new)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert (result["pairs"], result["pairs_missing"]) == (10, 1)
    assert (
        f"without them it is {without}, with each missing grade in favour of the new version it is "
        f"{in_favour}, and with each one against it {against}."
    ) in result["reason"]
    assert "Grade the answers of 1 task and run the check again." in result["reason"]
    assert "service" not in result["reason"]
    assert to_grade(result) == ["q9"]
