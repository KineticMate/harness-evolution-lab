"""``hel check`` from the settings file to the exit code."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from hel.check.judge import MIN_GROUPS, Judgement, count_groups, judge
from hel.check.runner import RunRecord, run_all
from hel.check.settings import CheckError, Task, load_settings, load_tasks
from hel.check.versions import prepared_copies

EXIT_CODES = {"BETTER": 0, "WORSE": 1, "NOT ENOUGH EVIDENCE": 3, None: 2}

FAILURES = {
    "crash": "crashes",
    "timeout": "timeouts",
    "no_valid_answer": "no_valid_answer",
    "reported_error": "reported_errors",
}


def check(*, yes: bool, as_json: bool) -> int:
    report: dict[str, Any] = {"verdict": None, "reason": ""}
    try:
        _check(report)
    except CheckError as exc:
        report["reason"] = str(exc)
    if as_json:
        print(json.dumps(report))
    elif report["verdict"]:
        print(_text(report))
    else:
        _say(f"No verdict. {report['reason']}")
    return EXIT_CODES[report["verdict"]]


def _check(report: dict[str, Any]) -> None:
    if sys.platform == "win32":
        raise CheckError("hel check needs macOS or Linux. On Windows, run it inside WSL.")
    folder = Path.cwd()
    settings = load_settings(folder)
    tasks = load_tasks(folder / settings.tasks)
    if count_groups(tasks) < MIN_GROUPS:
        _say("The verdict can only be NOT ENOUGH EVIDENCE.")
    with prepared_copies(folder, settings.tasks) as versions:
        _say(f"Left out of both copies: {', '.join(versions.left_out)}")
        report["old"] = {"commit": versions.commit}
        report["new"] = {}
        records = list(run_all(settings, tasks, versions))
    _add_result(report, tasks, records, judge(tasks, records))


def _add_result(
    report: dict[str, Any], tasks: list[Task], records: list[RunRecord], result: Judgement
) -> None:
    changes = list(result.changes.values())
    report |= {
        "verdict": result.verdict,
        "reason": result.reason,
        "difference": result.mean,
        "interval": [result.low, result.high],
        "improved": sum(change > 0 for change in changes),
        "worse": sum(change < 0 for change in changes),
        "unchanged": changes.count(0),
        "cost_usd": None,
    }
    for version in ("old", "new"):
        runs = [record for record in records if record.version == version]
        report[version] |= {"runs": len(runs), "correct": sum(run.passed for run in runs)}
        for status, name in FAILURES.items():
            report[version][name] = sum(run.status == status for run in runs)
    correct = {(task.id, version): 0 for task in tasks for version in ("old", "new")}
    for record in records:
        correct[record.task, record.version] += record.passed
    report["tasks"] = [
        {
            "id": task.id,
            "input": task.input,
            "old_correct": correct[task.id, "old"],
            "new_correct": correct[task.id, "new"],
            "change": ("unchanged", "improved", "worse")[
                (result.changes[task.id] > 0) - (result.changes[task.id] < 0)
            ],
        }
        for task in tasks
    ]


def _text(report: dict[str, Any]) -> str:
    low, high = report["interval"]
    return "\n".join(
        [
            report["verdict"],
            report["reason"],
            f"Difference in correct runs: {_points(report['difference'])} percentage points, "
            f"95% interval from {_points(low)} to {_points(high)}.",
            f"Tasks: {report['improved']} improved, {report['worse']} worse, "
            f"{report['unchanged']} unchanged.",
            "BETTER is not permission to release.",
            "This is an unreleased preview.",
        ]
    )


def _points(share: float) -> str:
    return f"{100 * share:+.1f}" if share else "0.0"


def _say(text: str) -> None:
    print(text, file=sys.stderr)
