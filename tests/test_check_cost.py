"""What a check costs: the estimate before it, the limit during it and the sum after it."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from check_project import PRINTING_AGENT, same

from hel.cli import main


def answers(*costs: object) -> list[dict]:
    return [{"output": "right", "cost_usd": cost} for cost in costs]


def runs_started(made) -> int:
    return "".join(made.starts()).count("start")


def plan(capsys) -> tuple[str, dict]:
    assert main(["check", "--json"]) == 2
    output = capsys.readouterr()
    return output.err, json.loads(output.out)


@pytest.mark.parametrize(
    ("settings", "said"),
    [
        (
            "cost_per_run_usd: 0.0125\n",
            "Cost: about USD 0.60 for 48 runs, at USD 0.0125 for each, from `cost_per_run_usd` in "
            "hel.yaml. Repeated runs cost extra.",
        ),
        (
            "cost_per_run_usd: 1.0e-12\nscorer: a\nreset: b\n",
            "Cost: about USD 0.000000000048 for 48 runs, at USD 0.000000000001 for each, from "
            "`cost_per_run_usd` in hel.yaml. Repeated runs cost extra. The cost of the scorer and "
            "the reset command is not included.",
        ),
    ],
)
def test_the_plan_shows_the_estimate_from_the_declared_cost(
    project, capsys, settings, said
) -> None:
    project(old=same("111"), new=same("111"), settings=settings + "cost_limit_usd: 2\n")

    text, result = plan(capsys)

    each = said.partition(", at ")[2].partition(" for each")[0]
    assert (
        f"\n{said}\nCost limit: USD 2.00. HEL starts no run that could pass it. It expects at most "
        f"{each} for a run until one reports its cost. Runs that cost more than HEL expects can "
        "pass the limit.\n"
    ) in text
    assert result["estimated_cost_usd"] in (0.6, 4.8e-11)
    # Nothing was run.
    assert (result["cost_usd"], result["runs_with_estimated_cost"]) == (0, 0)


def test_every_run_that_reports_a_cost_counts(project, capsys) -> None:
    """Also a crash, an error, a timeout and both attempts of a pair with a service failure. One
    run reports nothing and counts as much as the most expensive one. The declared cost no longer
    counts when a run has reported what it really cost."""
    old = {
        "q0": [{"output": "wrong", "cost_usd": 0.1, "hang": 60}],
        "q1": [{"output": "right", "cost_usd": 0.1, "exit": 3}],
        "q2": [{"error": "gave up", "cost_usd": 0.1}],
        "q3": [{"output": "right", "cost_usd": 0.1}] * 2,
    }
    new = {
        "q0": [{"output": "right", "cost_usd": 0.4}],
        "q1": [{"exit": 3}],
        "q2": [{"output": "right", "cost_usd": 0}],
        "q3": [{"error": "no quota", "cost_usd": 0.1, "exit": 75}, *answers(0.2)],
    }
    settings = "timeout_s: 1\ncost_per_run_usd: 5\n"
    project(old=old, new=new, agent=PRINTING_AGENT, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert result["old"]["timeouts"] == 1
    # 5 old runs of 0.1, then 0.4 + 0 + 0.1 + 0.2, and 0.4 for the run without a report.
    assert result["cost_usd"] == 1.6
    assert result["runs_with_estimated_cost"] == 1
    saved = [json.loads(line) for line in Path(result["results"]).read_text().splitlines()]
    costs = [run["cost_usd"] for run in saved]
    assert sorted(costs, key=str) == [0, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.2, 0.4, None]


def test_an_agent_that_costs_nothing_is_not_one_of_unknown_cost(project, capsys) -> None:
    steps = {"q0": answers(0)}
    project(old=steps, new=steps, agent=PRINTING_AGENT, runs=1)

    assert main(["check", "--yes"]) == 3

    assert "\nCost: USD 0.00.\n" in capsys.readouterr().out


def test_one_warning_names_a_reported_cost_that_is_no_number(project, monkeypatch, capsys) -> None:
    """Such a value is no report. The check goes on, and the number is an estimate."""
    monkeypatch.setenv("BILLING_KEY", "hunter2")
    steps = {"q0": answers("0.02 USD hunter2"), "q1": answers(-1), "q2": answers(0.1)}
    project(old=steps, new=steps | {"q0": answers(True)}, agent=PRINTING_AGENT, runs=1)

    assert main(["check", "--yes", "--json"]) == 3

    output = capsys.readouterr()
    result = json.loads(output.out)
    assert (result["cost_usd"], result["runs_with_estimated_cost"]) == (0.6, 4)
    (warning,) = [warning for warning in result["warnings"] if "cost_usd" in warning]
    assert "`cost_usd` was not a price in some runs (4), such as " in warning
    assert "A price is a number of at least 0 and below 1000000000." in warning
    assert "hunter2" not in warning
    assert output.err.count(warning) == 1


def test_a_price_of_nan_does_not_make_the_answer_wrong(project, capsys) -> None:
    """Python prints an unknown price in this way, although it is no JSON value. Anywhere else in
    the answer it still leaves no valid answer."""
    unknown = float("nan")
    old = {f"q{i}": answers(0.1) for i in range(8)}
    new = {f"q{i}": answers(unknown) for i in range(7)}
    new["q7"] = [{"output": unknown, "cost_usd": unknown}]
    project(old=old, new=new, agent=PRINTING_AGENT, runs=1)

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert (result["new"]["correct"], result["new"]["no_valid_answer"]) == (7, 1)
    assert "`cost_usd` was not a price in some runs (7), such as NaN. " in result["warnings"][1]


def test_without_a_declared_cost_the_newest_saved_check_gives_the_estimate(project, capsys) -> None:
    """The run without a report counts as much as in that check itself. Files of other versions of
    HEL and broken ones lie next to it."""
    made = project(
        old={"q0": answers(0.1), "q1": answers(None)},
        new={"q0": answers(0.1), "q1": answers(0.3)},
        agent=PRINTING_AGENT,
        runs=1,
    )
    main(["check", "--yes", "--json"])
    path = Path(json.loads(capsys.readouterr().out)["results"])
    path = path.rename(path.with_name("odd\nCost: none.jsonl"))
    with path.open("ab") as file:
        file.write(b'\xff\n[1]\n{"cost_usd": 9e999}\n{"task": "from an older HEL"}\n{"task": "q')
    time = path.stat().st_mtime
    for name, content, age in (
        ("20991231-235959-ffffff.jsonl", '{"cost_usd": 7}\n', 60),
        ("empty.jsonl", "", -1),
        ("old.jsonl", '{"task": "a", "passed": true}\n{"cost_usd": null}\n', -2),
        ("deep.jsonl", "[" * 100_000, -3),
    ):
        made.write(f".hel/{name}", content)
        os.utime(path.with_name(name), (time - age, time - age))
    path.with_name("folder.jsonl").mkdir()
    path.with_name("lost.jsonl").symlink_to("nowhere")
    path.with_name("closed.jsonl").touch(mode=0)
    os.mkfifo(path.with_name("pipe.jsonl"))

    text, result = plan(capsys)

    # Three runs of the file cost 0.1, 0.1 and 0.3, and two without a report count as 0.3 each.
    assert (
        "\nCost: about USD 0.88 for 4 runs, at USD 0.22 for each, the average of the 5 runs in "
        "'.hel/odd\\nCost: none.jsonl'. "
    ) in text
    assert result["estimated_cost_usd"] == 0.88
    # And room for 4 runs at a time that cost 0.08 more than the average.
    assert result["cost_limit_needed_usd"] == 1.2

    made.write("hel.yaml", (made.root / "hel.yaml").read_text() + "cost_per_run_usd: 0\n")
    assert "\nCost: about USD 0.00 for 4 runs, " in plan(capsys)[0]


def refused(made, capsys) -> dict:
    assert main(["check", "--yes", "--json"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert made.starts() == []
    assert result["verdict"] is None
    return result


def test_a_limit_without_a_known_cost_asks_for_a_declared_one(project, capsys) -> None:
    made = project(old=same("1"), new=same("1"), settings="cost_limit_usd: 5\n")

    result = refused(made, capsys)

    assert result["reason"].startswith("Nothing was run. `cost_limit_usd` is set, but HEL does not")
    assert "Set `cost_per_run_usd` in hel.yaml" in result["reason"]
    assert (result["estimated_cost_usd"], result["cost_limit_usd"]) == (None, 5)


def test_an_estimate_above_the_limit_names_the_limit_that_would_be_enough(project, capsys) -> None:
    """With floating-point numbers 48 x 0.07 is more than 3.36."""
    settings = "cost_per_run_usd: 0.07\ncost_limit_usd: "
    made = project(old=same("111"), new=same("111"), settings=settings + "3.35\n")

    result = refused(made, capsys)

    assert result["cost_limit_needed_usd"] == 3.36
    assert result["reason"] == (
        "Nothing was run. HEL expects a cost of about USD 3.36, and the limit is USD 3.35. A limit "
        "of USD 3.36 would be enough."
    )

    text = (made.root / "hel.yaml").read_text()
    made.write("hel.yaml", text.replace("3.35", "3.36"))
    assert "To approve: hel check --yes" in plan(capsys)[1]["reason"]


def test_a_check_that_reaches_its_limit_ends_without_a_verdict(project, capsys) -> None:
    """Each run costs ten times as much as declared. The third one ends exactly at the limit, and
    with floating-point numbers it would not fit."""
    settings = "parallel: 1\ncost_per_run_usd: 0.01\ncost_limit_usd: 0.3\n"
    steps = {f"q{i}": answers(0.1) for i in range(8)}
    made = project(old=steps, new=steps, agent=PRINTING_AGENT, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 2

    assert runs_started(made) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["reason"] == (
        "The check has reached its cost limit of USD 0.30: another run can cost USD 0.10. Stopped "
        "after 3 of 16 runs. Cost: USD 0.30. A limit of USD 1.60 would be enough."
    )
    assert (result["cost_usd"], result["cost_limit_needed_usd"]) == (0.3, 1.6)
    # Counts but no scores, and every run that was paid for is saved.
    assert not {"tasks", "difference", "interval"} & set(result)
    assert not {"runs", "correct", "crashes"} & (set(result["old"]) | set(result["new"]))
    assert len(Path(result["results"]).read_text().splitlines()) == 3


def test_runs_at_the_same_time_never_pass_the_limit_together(project, capsys) -> None:
    """After the first four runs exactly six more fit, whatever the order in which runs end."""
    settings = "cost_per_run_usd: 0.01\ncost_limit_usd: 1\n"
    steps = {f"q{i}": answers(0.1) for i in range(8)}
    made = project(old=steps, new=steps, agent=PRINTING_AGENT, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 2

    result = json.loads(capsys.readouterr().out)
    assert runs_started(made) == result["runs_finished"] == 10
    assert result["cost_usd"] == 1
    assert len(result["warnings"]) == 1  # Nothing passed the limit, so only the one about tools.


def test_a_run_waits_when_others_in_progress_can_make_room(project, capsys) -> None:
    """One run is eight times as expensive as the others. After it HEL must expect that from each
    run in progress, and only one at a time fits near the end. The whole check fits the limit."""
    settings = "cost_per_run_usd: 0.1\ncost_limit_usd: 1.6\n"
    cheap = {f"q{i}": answers(0.05) for i in range(8)}
    old = cheap | {"q0": answers(0.4)}
    made = project(old=old, new=cheap, agent=PRINTING_AGENT, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 3

    assert runs_started(made) == 16
    assert json.loads(capsys.readouterr().out)["cost_usd"] == 1.15


def test_the_limit_that_hel_names_is_enough_for_the_same_costs(project, capsys) -> None:
    """The last run of all is the cheapest one, and HEL does not know that before it ends. So a
    limit just below 1.20 is not enough, although it is above the estimate of 0.90."""
    old, new = ({f"q{i}": answers(0.3) for i in range(2)} for _ in range(2))
    new["q1"] = answers(0)
    made = project(old=old, new=new, agent=PRINTING_AGENT, runs=1, settings="parallel: 1\n")
    main(["check", "--yes"])
    assert made.starts()[-1] == "new q1 end"
    made.log.unlink()
    made.write("hel.yaml", (made.root / "hel.yaml").read_text() + "cost_limit_usd: 1.19\n")
    capsys.readouterr()
    result = refused(made, capsys)
    assert result["cost_limit_needed_usd"] == 1.2
    assert result["reason"].endswith(
        "A limit of USD 1.20 would be enough. It is above the expected cost, because HEL counts "
        "each run in progress as the most expensive one."
    )

    made.write("hel.yaml", (made.root / "hel.yaml").read_text().replace("1.19", "1.2"))
    assert main(["check", "--yes"]) == 3

    assert "\nCost: USD 0.90.\n" in capsys.readouterr().out


def test_a_limit_below_the_one_that_hel_names_can_be_enough(project, capsys) -> None:
    """One run costs 20 times as much as the others. HEL names a limit with room for four such
    runs at a time, but the estimate and the room for one are enough."""
    cheap = {f"q{i}": answers(0.05) for i in range(8)}
    made = project(old=cheap | {"q0": answers(1)}, new=cheap, agent=PRINTING_AGENT, runs=1)
    main(["check", "--yes"])
    made.log.unlink()
    settings = (made.root / "hel.yaml").read_text()
    made.write("hel.yaml", settings + "cost_limit_usd: 2.69\n")
    capsys.readouterr()
    result = refused(made, capsys)
    # 15 x 0.05 + 1, and 4 times the 0.890625 that this one run costs above the average.
    assert (result["estimated_cost_usd"], result["cost_limit_needed_usd"]) == (1.75, 5.32)

    made.write("hel.yaml", settings + "cost_limit_usd: 2.7\n")
    assert main(["check", "--yes"]) == 3

    output = capsys.readouterr()
    assert "It expects at most USD 1.00 for a run until one reports its cost. " in output.err
    assert "\nCost: USD 1.75.\n" in output.out


def test_a_finished_check_says_that_it_passed_its_limit(project, capsys) -> None:
    """Only the last run is expensive, and nobody knows that before it ends."""
    settings = "parallel: 1\ncost_per_run_usd: 0.1\ncost_limit_usd: 0.4\n"
    old, new = ({f"q{i}": answers(0.1) for i in range(2)} for _ in range(2))
    new["q1"] = answers(5)
    project(old=old, new=new, agent=PRINTING_AGENT, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 3

    output = capsys.readouterr()
    warning = (
        "The runs cost more than the limit of USD 0.40. HEL learns what a run costs only at its "
        "end, and the most expensive one cost USD 5.00."
    )
    result = json.loads(output.out)
    assert (result["cost_usd"], result["warnings"].count(warning)) == (5.3, 1)
    assert output.err.count(warning) == 1


def test_a_repeated_pair_counts_and_its_second_run_must_fit_too(project, capsys) -> None:
    """The first run of the repeated pair is more expensive, so its second run may not start.
    The amounts in the text are never lower than what the reports say."""
    settings = "parallel: 1\ncost_per_run_usd: 0.1\ncost_limit_usd: 0.4\n"
    failed = {"error": "no quota", "cost_usd": 0.1, "exit": 75}
    old = {"q0": [failed, *answers(0.1)], "q1": answers(0.1)}
    new = {"q0": answers(0.1, 0.1501), "q1": answers(0.1)}
    made = project(old=old, new=new, agent=PRINTING_AGENT, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 2

    result = json.loads(capsys.readouterr().out)
    starts = [line for line in made.starts() if "start" in line]
    assert starts == ["new q0 start", "old q0 start", "new q0 start"]
    # 6 runs for 0.3501 / 3 on average, and room for 0.0501 more in the last one, so 0.7503.
    assert result["cost_usd"] == 0.3501
    assert "Stopped after 3 of 6 runs. Cost: USD 0.351. A limit of USD 0.76 " in result["reason"]


def test_a_version_that_does_not_start_is_named_also_with_a_limit(project, capsys) -> None:
    """The check of the first tasks comes first. What those runs cost is in the JSON."""
    settings = "cost_per_run_usd: 0.1\ncost_limit_usd: 2\n"
    old = {f"q{i}": answers(0.2) for i in range(8)}
    new = {task: [{"exit": 3}] for task in old}
    made = project(old=old, new=new, agent=PRINTING_AGENT, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 2

    result = json.loads(capsys.readouterr().out)
    assert "The new version gave no valid answer" in result["reason"]
    assert (runs_started(made), result["cost_usd"]) == (8, 1.6)
    assert result["runs_with_estimated_cost"] == 4


def test_ctrl_c_while_a_run_waits_for_room(project, tmp_path, capsys) -> None:
    """The first run of q4 is expensive, so its second one waits for the three that hang."""
    agent = """
import json, os, pathlib, sys, time
question = json.load(sys.stdin)["input"]
log = pathlib.Path(os.environ["AGENT_LOG"])
with log.open("a") as file:
    file.write(question + "\\n")
if question == "q4":
    while len(log.read_text().splitlines()) < 8 + 4:
        time.sleep(0.01)
    log.with_name("done").touch()
if question > "q4":
    while question > "q5" or not log.with_name("done").exists():
        time.sleep(0.01)
    time.sleep(0.3)
    os.kill(os.getppid(), 2)
    time.sleep(60)
print(json.dumps({"output": "right", "cost_usd": 0.5 if question == "q4" else 0.1}))
"""
    settings = "cost_per_run_usd: 0.1\ncost_limit_usd: 3\n"
    made = project(old=same("1"), new=same("1"), agent=agent, settings=settings)

    assert main(["check", "--yes"]) == 2

    # 8 x 0.1 + 0.5, and three runs that count as 0.5 each.
    assert "Stopped after 9 of 16 runs. Cost: about USD 2.80. " in capsys.readouterr().err
    assert made.starts().count("q4") == 1
    assert os.listdir(tmp_path / "cache" / "hel" / "check") == []
