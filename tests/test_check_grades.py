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
    # One output that the scorer grades in one of the versions only.
    "+": ("same", "same", '{"pass": true}'),
    "-": ("same", "same", NO_GRADE),
    "=": ({"price": 5, "text": "same"}, {"text": " same", "price": 5.0}, NO_GRADE),
    "#": ({"price": 5, "text": "same"}, {"text": " same", "price": 5.0}, RULE),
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
        settings += "parallel: 20\n"
        made = project(old=same("", len(old)), new=same("", len(old)), runs=1)
        made.write("hel.yaml", settings)
        made.write("judge.sh", SCORER)
        made.write("agent.sh", agent("old", old))
        made.commit()
        made.write("agent.sh", agent("new", new))
        return made

    return make


def to_grade(result: dict) -> list[str]:
    names = {task["id"]: task["input"] for task in result["tasks"]}
    return [names[task] for task in result["tasks_to_grade"]]


def test_wrong_answers_that_lose_their_grade_are_no_gain(graded, capsys) -> None:
    """The scorer has no grade for the crash either, but only an answer can wait for one. For q7
    it grades the same answer in one version only, so that difference is not known."""
    graded(old="0000000+0000", new="000000c-????")

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert [result["old"][name] for name in ("correct", "runs", "without_grade")] == [1, 12, 0]
    assert [result["new"][name] for name in ("correct", "runs", "without_grade")] == [0, 7, 5]
    assert result["new"]["crashes"] == 1
    assert (result["pairs_missing"], result["pairs_same_without_grade"]) == (5, 0)
    assert "have no result, because of missing grades. Grade the answers of 5" in result["reason"]
    assert to_grade(result) == ["q7", "q8", "q9", "q10", "q11"]
    task = result["tasks"][7]
    assert [task[f"old_{name}"] for name in ("correct", "without_grade")] == [1, 0]
    assert [task[f"new_{name}"] for name in ("correct", "without_grade")] == [0, 1]
    # Another run would leave the same answers without a grade.
    assert result["runs_repeated"] == 0
    saved = [json.loads(line) for line in Path(result["results"]).read_text().splitlines()]
    grades = [run["passed"] for run in saved if run["version"] == "new"]
    assert (grades.count(None), grades.count(False)) == (5, 7)


def test_tasks_with_the_same_answer_need_no_grade(graded, capsys) -> None:
    """The author graded 6 of 18 tasks. Both versions answer all others in the same way."""
    graded(old="000000============", new="111111============")

    assert main(["check", "--yes"]) == 0

    output = capsys.readouterr().out
    assert output.splitlines()[0] == "BETTER"
    assert "+33.3 percentage points" in output
    assert "Tasks: 6 improved, 0 worse, 12 unchanged." in output
    assert "The old version: 0 of 6 graded runs correct, 12 without a grade; crashes 0" in output
    assert "The new version: 6 of 6 graded runs correct, 12 without a grade; crashes 0" in output
    assert "In 12 of 18 pairs of runs both answers are the same and have no grade." in output
    assert "without a result" not in output
    assert "to grade" not in output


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


@pytest.mark.parametrize(
    ("old", "new", "code", "missing", "reason", "tasks"),
    [
        # Exactly 10%, one pair for each cause. All other tasks improve.
        ("0" * 18 + "?1", "1" * 18 + "?s", 0, 2, "above zero", []),
        # Exactly 10%, and the grade can change the verdict.
        (
            "0" * 5 + "1" * 13 + "?1",
            "1" * 18 + "?s",
            3,
            2,
            "Here a service failure counts as a failed run. Grade the answers of 1 task and",
            ["q18"],
        ),
        # More than 10%, and without the service no grade can bring a verdict.
        (
            "0" * 7 + "??1",
            "1" * 7 + "?ss",
            3,
            3,
            "because of service failures and missing grades. Run the check again when the service "
            "works and more answers have a grade.",
            [],
        ),
    ],
)
def test_missing_grades_together_with_service_failures(
    graded, capsys, old, new, code, missing, reason, tasks
) -> None:
    graded(old=old, new=new)

    assert main(["check", "--yes", "--json"]) == code

    result = json.loads(capsys.readouterr().out)
    assert result["pairs_missing"] == missing
    assert result["missing_because_of"] == "service failures and missing grades"
    assert result["old"]["without_grade"] == old.count("?")
    assert reason in result["reason"]
    assert to_grade(result) == tasks


@pytest.mark.parametrize(
    ("old", "new", "advice"),
    [
        ("????????==", "????????==", "Grade the answers of 8 tasks and run the check again."),
        # The new version breaks a rule in clearly more runs, but nobody has judged an answer.
        ("========", "########", "Grades cannot change this verdict. What helps is more different"),
    ],
)
def test_no_answer_has_a_grade(graded, capsys, old, new, advice) -> None:
    graded(old=old, new=new)

    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr().out
    first, _, reason, tasks, *_ = output.splitlines()
    assert first == "NOT ENOUGH EVIDENCE"
    assert reason.startswith("The scorer graded no answer, so nothing shows which version is bett")
    assert advice in reason
    assert "luck" not in output
    # Only different answers are worth grading.
    named = [number for number in range(len(old)) if f'"q{number}"' in tasks]
    assert named == [number for number, step in enumerate(old) if step == "?"]
    assert tasks.startswith("Tasks to grade (8): ") == bool(named)
    assert ("rule pays twice: 8 of 8 runs, before 0 of 8" in output) == ("#" in new)


def test_a_rule_broken_in_a_run_without_a_grade_rules_out_better(graded, capsys) -> None:
    """Without the broken rule the grade would decide. With it no grade can bring BETTER back, so
    the answer is not worth grading."""
    graded(old="0000111111", new="111111111!")

    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr().out
    first, _, reason, *_ = output.splitlines()
    assert first == "NOT ENOUGH EVIDENCE (rule pays twice: 1 of 10 runs, before 0 of 10)"
    assert "broke a critical rule in more runs than the old one" in reason
    assert "without a result because of missing grades: 1 of 10." in output
    assert "to grade" not in output
