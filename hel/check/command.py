"""``hel check`` from the settings file to the exit code.

One dictionary collects everything there is to say. ``--json`` prints it as it is. Standard
output holds only the result, so that its first line is the verdict.
"""

from __future__ import annotations

import json
import signal
import sys
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from hel.check.judge import MIN_GROUPS, Judgement, count_groups, judge
from hel.check.runner import RunRecord, run_all
from hel.check.settings import CheckError, Settings, Task, load_settings, load_tasks
from hel.check.store import Store
from hel.check.versions import Versions, prepared_copies

EXIT_CODES = {"BETTER": 0, "WORSE": 1, "NOT ENOUGH EVIDENCE": 3, None: 2}
FAILURES = {
    "crash": "crashes",
    "timeout": "timeouts",
    "no_valid_answer": "no_valid_answer",
    "reported_error": "reported_errors",
}
PREVIEW = "This is an unreleased preview of hel check. Some protections are still missing."
NAMES_SHOWN = 10


def check(*, yes: bool, as_json: bool) -> int:
    report: dict[str, Any] = {"verdict": None, "reason": "", "preview": PREVIEW}
    try:
        _check(report, yes=yes, approve="hel check --yes --json" if as_json else "hel check --yes")
        if not as_json:
            print(_result_text(report))
    except CheckError as exc:
        report["reason"] = str(exc)
    except KeyboardInterrupt:
        done, planned = report.get("runs_finished", 0), report.get("runs_planned", 0)
        report["reason"] = f"Stopped after {done} of {planned} runs. Cost: unknown."
    except Exception as exc:
        # Python would end with 1, and here 1 means WORSE.
        traceback.print_exc()
        report["verdict"] = None
        report["reason"] = f"Unexpected error inside HEL: {type(exc).__name__}: {exc}"
    if as_json:
        print(json.dumps(report))
    elif report["verdict"] is None:
        _say(f"\nNo verdict. {report['reason']}")
    return EXIT_CODES[report["verdict"]]


def _check(report: dict[str, Any], *, yes: bool, approve: str) -> None:
    if sys.platform == "win32":
        raise CheckError("hel check needs macOS or Linux. On Windows, run it inside WSL.")
    folder = Path.cwd()
    settings = load_settings(folder)
    tasks = load_tasks(folder / settings.tasks)
    with _stop_signals(), prepared_copies(folder, settings.tasks) as versions:
        _add_plan(report, settings, tasks, versions)
        _say(_plan_text(report, settings, len(tasks), versions))
        if not yes:
            _ask(approve)
        copies = (versions.old, versions.new)
        store = Store(folder, [*copies, *(copy / versions.folder for copy in copies)])
        report["results"] = str(store.path)
        records = []
        for record in run_all(settings, tasks, versions):
            store.save(record)
            records.append(record)
            report["runs_finished"] = len(records)
            if sys.stderr.isatty():
                end = "\n" if len(records) == report["runs_planned"] else ""
                progress = f"\r{len(records)} of {report['runs_planned']} runs finished"
                print(progress, end=end, file=sys.stderr, flush=True)
    _add_result(report, tasks, records, judge(tasks, records))


@contextmanager
def _stop_signals() -> Iterator[None]:
    """Let Ctrl-C, a closed terminal and a kill all end the check with a clean-up.

    The agent runs in a session of its own, so without this it would go on alone. Only the first
    signal counts, because a second one would interrupt the clean-up.
    """
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    # What the user ignores, for example with nohup, stays ignored.
    previous = {s: signal.getsignal(s) for s in signals if signal.getsignal(s) != signal.SIG_IGN}

    def stop(*_: object) -> None:
        for number in previous:
            signal.signal(number, signal.SIG_IGN)
        raise KeyboardInterrupt

    for number in previous:
        signal.signal(number, stop)
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _ask(approve: str) -> None:
    if not sys.stdin.isatty():
        raise CheckError(
            f"Nothing was run, because there is no terminal to ask in. To approve: {approve}"
        )
    print("Start these runs? [y/N] ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip().lower() not in ("y", "yes"):
        raise CheckError("Nothing was run.")


def _add_plan(
    report: dict[str, Any], settings: Settings, tasks: list[Task], versions: Versions
) -> None:
    groups = count_groups(tasks)
    warnings = [
        "Your agent's tools are real. Each run can send messages, change data and cost money."
    ]
    if groups < MIN_GROUPS:
        warnings.append(
            f"The verdict can only be NOT ENOUGH EVIDENCE: the task file has {groups} different "
            f"{'group' if groups == 1 else 'groups'} of tasks, and a verdict needs {MIN_GROUPS}."
        )
    report |= {
        "old": {"commit": versions.commit},
        "new": {},
        "changed_files": versions.changed,
        "untracked_files": versions.untracked,
        "left_out": versions.left_out,
        "groups": groups,
        "runs_planned": 2 * settings.runs * len(tasks),
        "runs_finished": 0,
        "cost_usd": None,
        "warnings": warnings,
    }


def _plan_text(report: dict[str, Any], settings: Settings, tasks: int, versions: Versions) -> str:
    return "\n".join(
        [
            PREVIEW,
            f'Old version: {versions.commit[:7]} "{versions.subject}"',
            "New version: the current files",
            _names("Changed files", versions.changed),
            _names("Untracked files", versions.untracked),
            _names("Left out of both copies", versions.left_out),
            f"Both versions start with: {settings.agent}",
            f"Runs: {tasks} tasks x {settings.runs} runs x 2 versions = {report['runs_planned']}, "
            f"one at a time, each at most {settings.timeout_s:g} s",
            "Cost: unknown",
            *(f"Warning: {warning}" for warning in report["warnings"]),
            "Ignored files such as .env are the same in both versions, so a change there is not "
            "measured.",
            "The agent will not find the project's git history.",
        ]
    )


def _names(title: str, names: list[str]) -> str:
    # An odd name must not break the output or pass for a line of it.
    shown = [name if name.isprintable() else repr(name) for name in names[:NAMES_SHOWN]]
    more = f" and {len(names) - NAMES_SHOWN} more" if len(names) > NAMES_SHOWN else ""
    return f"{title} ({len(names)}): {', '.join(shown) or 'none'}{more}"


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


def _result_text(report: dict[str, Any]) -> str:
    low, high = report["interval"]
    lines = [
        report["verdict"],
        report["reason"],
        f"Difference in correct runs: {_points(report['difference'])} percentage points, "
        f"95% interval from {_points(low)} to {_points(high)}.",
        f"Tasks: {report['improved']} improved, {report['worse']} worse, "
        f"{report['unchanged']} unchanged.",
    ]
    for change in ("improved", "worse"):
        names = [
            f"{task['id']} {json.dumps(task['input'], ensure_ascii=False)[:60]}"
            for task in report["tasks"]
            if task["change"] == change
        ]
        if names:
            lines.append(f"  {_names(change, names)}")
    for version in ("old", "new"):
        counts = report[version]
        lines.append(
            f"The {version} version: {counts['correct']} of {counts['runs']} runs correct; "
            + ", ".join(f"{name.replace('_', ' ')} {counts[name]}" for name in FAILURES.values())
        )
    return "\n".join(
        [
            *lines,
            "BETTER is not permission to release. A check only says whether the edit helped on "
            "these tasks.",
            PREVIEW,
            f"All runs: {report['results']}",
        ]
    )


def _points(share: float) -> str:
    return f"{100 * share:+.1f}" if share else "0.0"


def _say(text: str) -> None:
    print(text, file=sys.stderr)
