"""What a check costs: the estimate before it, the limit during it and the sum after it."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from check_project import same

from hel.cli import main

# A step of this agent is the object that it prints, apart from "exit", "sleep" before the answer
# and "hang" after it. The log says when a run starts and ends.
AGENT = """
import json, os, pathlib, sys, time
question = json.load(sys.stdin)["input"]
script = json.loads(pathlib.Path("script.json").read_text())
line = script["version"] + " " + question
path = pathlib.Path(os.environ["AGENT_LOG"])
def log(event):
    with path.open("a") as file:
        file.write(f"{line} {event}\\n")
repeat = path.read_text().count(line + " start") if path.exists() else 0
log("start")
step = script["steps"][question][repeat]
code = step.pop("exit", 0)
hang = step.pop("hang", 0)
time.sleep(step.pop("sleep", 0))
if step:
    print(json.dumps(step), flush=True)
time.sleep(hang)
log("end")
sys.exit(code)
"""


def answers(*costs: object) -> list[dict]:
    return [{"output": "right", "cost_usd": cost} for cost in costs]


def runs_started(made) -> int:
    return "".join(made.starts()).count("start")


def plan(capsys) -> tuple[str, dict]:
    assert main(["check", "--json"]) == 2
    output = capsys.readouterr()
    return output.err, json.loads(output.out)


def test_the_plan_says_that_the_cost_is_unknown_and_how_to_change_that(project, capsys) -> None:
    project(old=same("1"), new=same("1"))

    text, result = plan(capsys)

    assert "\nCost: unknown. " in text
    assert "`cost_usd` next to `output`" in text and "`cost_per_run_usd` in hel.yaml" in text
    assert "\nCost limit: none (`cost_limit_usd` in hel.yaml)\n" in text
    assert "not included" not in text
    assert (result["estimated_cost_usd"], result["cost_limit_usd"]) == (None, None)


@pytest.mark.parametrize(
    ("settings", "left_out"),
    [
        ("", ""),
        ("scorer: a\nreset: b\n", " The cost of the scorer and the reset command is not included."),
    ],
)
def test_the_plan_shows_the_estimate_from_the_declared_cost(
    project, capsys, settings, left_out
) -> None:
    settings += "cost_per_run_usd: 0.0125\ncost_limit_usd: 2\n"
    project(old=same("111"), new=same("111"), settings=settings)

    text, result = plan(capsys)

    assert (
        "\nCost: about USD 0.60 for 48 runs, at USD 0.0125 for each, from `cost_per_run_usd` in "
        f"hel.yaml. Repeated runs cost extra.{left_out}\n"
    ) in text
    assert "\nCost limit: USD 2.00. " in text
    assert (result["estimated_cost_usd"], result["cost_limit_usd"]) == (0.6, 2)
    assert (result["cost_usd"], result["runs_with_estimated_cost"]) == (0, 0)


def test_every_run_that_reports_a_cost_counts(project, capsys) -> None:
    """Also a crash, an error, a timeout and both attempts of a pair with a service failure. One
    run reports nothing and counts as much as the most expensive one."""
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
    project(old=old, new=new, agent=AGENT, runs=1, settings="timeout_s: 1\n")

    assert main(["check", "--yes", "--json"]) == 3

    result = json.loads(capsys.readouterr().out)
    assert result["old"]["timeouts"] == 1
    # 5 old runs of 0.1, then 0.4 + 0 + 0.1 + 0.2, and 0.4 for the run without a report.
    assert result["cost_usd"] == 1.6
    assert result["runs_with_estimated_cost"] == 1
    saved = [json.loads(line) for line in Path(result["results"]).read_text().splitlines()]
    costs = [run["cost_usd"] for run in saved]
    assert sorted(costs, key=str) == [0, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.2, 0.4, None]


@pytest.mark.parametrize(
    ("costs", "settings", "said"),
    [
        ([1.001, 2.002], "", "Cost: USD 3.01."),
        ([0, 0], "", "Cost: USD 0.00."),
        ([0, 1e-12], "", "Cost: USD 0.000000000001."),
        ([None, None], "", "Cost: unknown."),
        # What a run really cost replaces what the user declared.
        (
            [0.1, None],
            "cost_per_run_usd: 5\n",
            "Cost: about USD 0.20. Runs without a cost report (1) count as USD 0.10 each.",
        ),
        (
            [None, None],
            "cost_per_run_usd: 5\n",
            "Cost: about USD 10.00. Runs without a cost report (2) count as USD 5.00 each.",
        ),
    ],
)
def test_the_result_says_what_the_check_cost_and_what_is_an_estimate(
    project, capsys, costs, settings, said
) -> None:
    old, new = ({"q0": answers(cost)} for cost in costs)
    project(old=old, new=new, agent=AGENT, runs=1, settings=settings)

    assert main(["check", "--yes"]) == 3

    assert f"\n{said}\n" in capsys.readouterr().out


def test_one_warning_names_a_reported_cost_that_is_no_number(project, monkeypatch, capsys) -> None:
    """Such a value is no report. The check goes on, and the number is an estimate."""
    monkeypatch.setenv("BILLING_KEY", "hunter2")
    steps = {"q0": answers("0.02 USD hunter2"), "q1": answers(-1), "q2": answers(0.1)}
    project(old=steps, new=steps | {"q0": answers(True)}, agent=AGENT, runs=1)

    assert main(["check", "--yes", "--json"]) == 3

    output = capsys.readouterr()
    result = json.loads(output.out)
    assert (result["cost_usd"], result["runs_with_estimated_cost"]) == (0.6, 4)
    (warning,) = [warning for warning in result["warnings"] if "cost_usd" in warning]
    assert "`cost_usd` was not a number of at least 0 in some runs (4), such as " in warning
    assert "hunter2" not in warning
    assert output.err.count(warning) == 1


def test_without_a_declared_cost_the_newest_saved_check_gives_the_estimate(project, capsys) -> None:
    """The run without a report counts as much as in that check itself. Files of other versions of
    HEL and broken ones lie next to it."""
    made = project(
        old={"q0": answers(0.1), "q1": answers(None)},
        new={"q0": answers(0.1), "q1": answers(0.3)},
        agent=AGENT,
        runs=1,
    )
    main(["check", "--yes", "--json"])
    path = Path(json.loads(capsys.readouterr().out)["results"])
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

    text, result = plan(capsys)

    # Three runs of the file cost 0.1, 0.1 and 0.3, and two without a report count as 0.3 each.
    assert (
        "\nCost: about USD 0.88 for 4 runs, at USD 0.22 for each, the average of the 5 runs in "
        f".hel/{path.name}. "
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
    made = project(old=steps, new=steps, agent=AGENT, runs=1, settings=settings)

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
    made = project(old=steps, new=steps, agent=AGENT, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 2

    result = json.loads(capsys.readouterr().out)
    assert runs_started(made) == result["runs_finished"] == 10
    assert result["cost_usd"] == 1


def test_a_run_waits_when_others_in_progress_can_make_room(project, capsys) -> None:
    """One run is eight times as expensive as the others. After it HEL must expect that from each
    run in progress, and only one at a time fits near the end. The whole check fits the limit."""
    settings = "cost_per_run_usd: 0.1\ncost_limit_usd: 1.6\n"
    cheap = {f"q{i}": answers(0.05) for i in range(8)}
    old = cheap | {"q0": answers(0.4)}
    made = project(old=old, new=cheap, agent=AGENT, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 3

    assert runs_started(made) == 16
    assert json.loads(capsys.readouterr().out)["cost_usd"] == 1.15


def test_the_limit_that_hel_names_is_enough_for_the_same_costs(project, capsys) -> None:
    """The last run of all is the cheapest one, and HEL does not know that before it ends."""
    steps = {f"q{i}": answers(0.3) for i in range(4)}
    new = steps | {"q3": answers(0)}
    made = project(old=steps, new=new, agent=AGENT, runs=1, settings="parallel: 1\n")
    main(["check", "--yes"])
    assert made.starts()[-2] == "new q3 start"
    made.log.unlink()
    made.write("hel.yaml", (made.root / "hel.yaml").read_text() + "cost_limit_usd: 0.01\n")
    capsys.readouterr()
    result = refused(made, capsys)
    needed = result["cost_limit_needed_usd"]
    assert needed == 2.4
    assert "It leaves room for single runs that cost more than the average." in result["reason"]

    made.write("hel.yaml", (made.root / "hel.yaml").read_text().replace("0.01", str(needed)))
    assert main(["check", "--yes"]) == 3

    assert "\nCost: USD 2.10.\n" in capsys.readouterr().out


def test_a_repeated_pair_counts_and_its_second_run_must_fit_too(project, capsys) -> None:
    """The first run of the repeated pair is more expensive, so its second run may not start."""
    settings = "parallel: 1\ncost_per_run_usd: 0.1\ncost_limit_usd: 0.4\n"
    failed = {"error": "no quota", "cost_usd": 0.1, "exit": 75}
    old = {"q0": [failed, *answers(0.1)], "q1": answers(0.1)}
    new = {"q0": answers(0.1, 0.15), "q1": answers(0.1)}
    made = project(old=old, new=new, agent=AGENT, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 2

    result = json.loads(capsys.readouterr().out)
    starts = [line for line in made.starts() if "start" in line]
    assert starts == ["new q0 start", "old q0 start", "new q0 start"]
    # 6 runs for 0.35 / 3 on average, and room for 0.05 more in the last one.
    assert "Stopped after 3 of 6 runs. Cost: USD 0.35. A limit of USD 0.75 " in result["reason"]


def test_a_version_that_does_not_start_is_named_also_with_a_limit(project, capsys) -> None:
    """The check of the first tasks comes first. What those runs cost is in the JSON."""
    settings = "cost_per_run_usd: 0.1\ncost_limit_usd: 2\n"
    old = {f"q{i}": answers(0.2) for i in range(8)}
    new = {task: [{"exit": 3}] for task in old}
    made = project(old=old, new=new, agent=AGENT, runs=1, settings=settings)

    assert main(["check", "--yes", "--json"]) == 2

    result = json.loads(capsys.readouterr().out)
    assert "The new version does not start" in result["reason"]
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
