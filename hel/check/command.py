"""``hel check`` from the settings file to the exit code.

One dictionary collects everything there is to say. ``--json`` prints it as it is. Standard
output holds only the result, so that its first line is the verdict.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import signal
import sys
import traceback
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import asdict, replace
from pathlib import Path, PurePath
from typing import Any

from hel.check.copies import NAMES_SHOWN, list_names, shortened, shown_name
from hel.check.cost import (
    HIGHEST_PRICE,
    USD,
    Costs,
    estimate,
    full_cents,
    limit_needed,
    lowest_limit,
    units,
    usd,
)
from hel.check.disk import DiskFull, gb
from hel.check.entry import INTERPRETER, split_runner
from hel.check.environment import (
    SYSTEM_LIMITS,
    CopyEnvironment,
    check_own_files,
    folder_names,
    virtual_environment,
)
from hel.check.judge import (
    START_TASKS,
    Judgement,
    count_groups,
    judge,
    start_problem,
    too_few_tasks,
)
from hel.check.runner import INPUT_SHOWN, CostLimit, RunRecord, plan_pairs, run_pairs
from hel.check.settings import CheckError, Settings, Task, load_settings, load_tasks
from hel.check.store import Store, saved_costs
from hel.check.versions import (
    WORKING_FOLDERS,
    Request,
    Versions,
    folders_per_run,
    prepared_copies,
)
from hel.check.warn import warnings_after

EXIT_CODES = {"BETTER": 0, "WORSE": 1, "NOT ENOUGH EVIDENCE": 3, None: 2}
FAILURES = {
    "crash": "crashes",
    "timeout": "timeouts",
    "no_valid_answer": "no_valid_answer",
    "reported_error": "reported_errors",
}
SCRIPTS = {"scorer": "scorer", "reset": "reset command"}  # the setting and its name for the user
PREVIEW = "This is a preview of hel check. Some protections are still missing."
NOT_A_RELEASE = (
    "BETTER is not permission to release. A check only says whether the edit helped on these tasks."
)
RULES_IN_FIRST_LINE = 3
NAME_LENGTH = 100
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # all but the end of a line and the tab


def check(request: Request, *, yes: bool, as_json: bool, fail_on: str | None) -> int:
    if sys.stderr is None:  # as with `2>&-` in a shell
        sys.stderr = open(os.devnull, "w")  # noqa: SIM115 - it stays open until the end
    words = ["hel", "check", *request.options(), "--yes", *(["--json"] if as_json else [])]
    approve = shlex.join(words + (["--fail-on", fail_on] if fail_on else []))
    report: dict[str, Any] = {"verdict": None, "reason": "", "preview": PREVIEW}
    try:
        _check_and_print(report, request, yes=yes, as_json=as_json, approve=approve)
    except OSError as exc:
        # The disk is full, or the reader of a pipe is gone. Python writes what is left once more
        # at its end, and another failure there would change the exit code.
        for stream in filter(None, (sys.stdout, sys.stderr)):
            try:
                stream.flush()
            except OSError:
                os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())
        report["verdict"] = None
        with suppress(OSError):
            _say(f"\nNo verdict. The result could not be written: {exc}")
    if fail_on and report["verdict"] == "NOT ENOUGH EVIDENCE":
        return 0
    return EXIT_CODES[report["verdict"]]


def _check_and_print(
    report: dict[str, Any], request: Request, *, yes: bool, as_json: bool, approve: str
) -> None:
    text = ""
    try:
        result = _check(report, request, yes=yes, approve=approve)
        if not as_json:
            text = _result_text(report | result, result["warnings"][len(report["warnings"]) :])
    except DiskFull as exc:
        report["reason"] = f"{exc} {_stopped_text(report)}"
    except CostLimit as exc:
        enough = usd(round(report["cost_limit_needed_usd"] * USD))
        report["reason"] = f"{exc} {_stopped_text(report)} A limit of {enough} would be enough."
    except CheckError as exc:
        report["reason"] = str(exc)
        if "results" in report:
            report["reason"] += f"\n{_stopped_text(report)}"
            if report["runs_finished"]:
                report["reason"] += f" All runs: {report['results']}"
    except KeyboardInterrupt:
        report["reason"] = _stopped_text(report)
    except Exception as exc:
        # Python would end with 1, and here 1 means WORSE.
        report["reason"] = f"Unexpected error inside HEL: {type(exc).__name__}: {exc}"
        # An error from the copy of a folder has the numbers in its text only.
        limits = [os.strerror(n) for n in SYSTEM_LIMITS if f"[Errno {n}]" in str(exc)]
        if limits:
            report["reason"] = (
                f"The system reached a limit: {limits[0]}. A lower `parallel` in hel.yaml can help."
            )
        else:
            traceback.print_exc()
    else:
        # In one step at the end. A stopped check has no verdict and shows no scores.
        report |= result
    if as_json:
        print(json.dumps(report), flush=True)
    elif report["verdict"] is None:
        # It can show what a program printed, and that must not clear the screen or change colours.
        reason = CONTROL.sub(lambda found: repr(found[0])[1:-1], report["reason"])
        _say(f"\nNo verdict. {reason}")
    else:
        if isinstance(sys.stdout, io.TextIOWrapper):
            # A letter that the terminal cannot show must not cost the user the verdict.
            sys.stdout.reconfigure(errors="backslashreplace")
        print(text, flush=True)


def _check(report: dict[str, Any], request: Request, *, yes: bool, approve: str) -> dict[str, Any]:
    if sys.platform == "win32":
        raise CheckError("hel check needs macOS or Linux. On Windows, run it inside WSL.")
    folder = Path.cwd()
    settings = load_settings(folder)
    tasks = load_tasks(folder / settings.tasks, settings.scorer)
    with _stop_signals(), prepared_copies(folder, settings, request) as versions:
        settings = replace(settings, parallel=versions.parallel)
        # Git ignores installed packages, so both versions use those of the current files.
        virtual = virtual_environment(versions.new.place)
        environments = {
            name: CopyEnvironment(f"{name} version", version.agent, version.place, virtual)
            for name, version in (("old", versions.old), ("new", versions.new))
        }
        _require_scripts(settings, environments["new"])
        _add_plan(report, settings, tasks, versions, environments)
        known, source = _known_costs(folder, settings)
        cost_text = _estimate_costs(report, settings, known, source)
        _say(_plan_text(report, settings, len(tasks), versions, environments["new"], cost_text))
        _require_enough_limit(report, settings, known)
        if not yes:
            _ask(approve)
        as_original = environments["new"].repair_to(versions.new.place.root)
        store = Store(folder, (versions.old.place.copy, versions.new.place.copy), as_original)
        records: list[RunRecord] = []
        own_files = check_own_files(environments, versions.home, store.clean)
        for name, user in SCRIPTS.items():
            if script := getattr(settings, name):
                environments[name] = environments["new"].for_script(user, script)
                only = {name: environments[name]}
                found = check_own_files(only, versions.home, store.clean)
                own_files[name] = {key: found[key] for key in ("verified", "reason")}
        report["own_files"] = own_files
        _say(_own_files_text(own_files))
        report["results"] = str(store.path)
        repeated: set[tuple[str, int]] = set()
        pairs = plan_pairs(settings.runs, tasks)
        first = min(START_TASKS, len(tasks))
        costs = Costs(known, units(settings.cost_limit_usd))
        try:
            for part in (pairs[:first], pairs[first:]):
                with closing(
                    run_pairs(part, settings, versions.home, environments, store.clean, costs)
                ) as runs:
                    for record in runs:
                        records.append(store.save(record))
                        _count(report, record, repeated)
                if problem := start_problem(records):
                    raise CheckError(problem)
        finally:
            _add_costs(report, costs, settings.parallel, store.clean)
        if sys.stderr.isatty():
            _say("")
    result = _result(report, tasks, judge(tasks, records), store.clean)
    numbers, warnings = warnings_after(tasks, records, settings)
    for version in ("old", "new"):
        result[version] |= numbers.pop(version)
    return result | numbers | {"warnings": [*report["warnings"], *warnings]}


@contextmanager
def _stop_signals() -> Iterator[None]:
    """Let Ctrl-C, a closed terminal and a kill all end the check with a clean-up.

    The agent runs in a session of its own, so without this it would go on alone. Only the first
    signal counts, because a second one would interrupt the clean-up.
    """
    signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
    # What the user ignores, for example with nohup, stays ignored.
    previous = {s: signal.getsignal(s) for s in signals if signal.getsignal(s) != signal.SIG_IGN}

    def stop(*_: object) -> None:
        # Not SIG_IGN: Python shows an error for a second signal that came at the same moment.
        for number in previous:
            signal.signal(number, lambda *_: None)
        raise KeyboardInterrupt

    for number in previous:
        signal.signal(number, stop)
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _require_scripts(settings: Settings, environment: CopyEnvironment) -> None:
    """A mistake in the name of a script would show only after paid runs."""
    copy = environment.copy
    for name in SCRIPTS:
        _, words = split_runner(shlex.split(getattr(settings, name) or ""))
        program, script = (*words, "", "")[:2]
        if (
            INTERPRETER.fullmatch(os.path.basename(program))
            and not script.startswith("-")
            # Without an ending it can name something else, as in `bun run judge`.
            and PurePath(script).suffix
            and not os.path.exists(copy / environment.folder / environment.repair_to(copy)(script))
        ):
            raise CheckError(
                f"`{name}` names {shown_name(script)}, and the copy of the project in which it "
                "runs does not have this file. Put it into the project or write its full path. "
                "Nothing was run."
            )


def _ask(approve: str) -> None:
    if not sys.stdin.isatty():
        raise CheckError(
            f"Nothing was run, because there is no terminal to ask in. To approve: {approve}"
        )
    print("Start these runs? [y/N] ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip().lower() not in ("y", "yes"):
        raise CheckError("Nothing was run.")


def _add_plan(
    report: dict[str, Any],
    settings: Settings,
    tasks: list[Task],
    versions: Versions,
    environments: dict[str, CopyEnvironment],
) -> None:
    warnings = [
        "Your agent's tools are real. Each run can send messages, change data and cost money.",
        *versions.warnings,
    ]
    if missing := too_few_tasks(tasks):
        warnings.append(f"The verdict can only be NOT ENOUGH EVIDENCE. {missing}")
    if settings.reset and settings.parallel > 1:
        warnings.append(
            f"`parallel` is {settings.parallel} and `reset` is set, so runs at the same time can "
            "erase each other's state. `parallel: 1` avoids this."
        )
    others = {name for version in environments.values() for name in version.others}
    task_file = os.path.normpath(os.path.join(versions.new.place.folder, settings.tasks))
    if environments["new"].holds_path(versions.new.place.root / task_file):
        others.add(task_file)
    if others:
        named = list_names("Files with a full path into your project folder", sorted(others))
        warnings.append(
            f"{named}. HEL leaves them as they are, so both versions can use what lies there and "
            "not their own copy."
        )
    source = versions.source._asdict()
    report |= {
        "old": {
            "agent": versions.old.agent,
            "folder": versions.old.place.folder or ".",
            **{name: source.get(name) for name in ("commit", "branch", "branch_commit", "file")},
            "service_failures": 0,
        },
        "new": {
            "agent": versions.new.agent,
            "folder": versions.new.place.folder or ".",
            "service_failures": 0,
        },
        "scorer": settings.scorer,
        "reset": settings.reset,
        "changed_files": versions.changed,
        "untracked_files": versions.untracked,
        "left_out": versions.left_out,
        "copy_on_write": not versions.copy_size,
        "parallel": settings.parallel,
        "files_with_original_path": sorted(others),
        "environment": environments["new"].virtual,
        "runs_share_packages": environments["new"].shares_packages,
        "groups": count_groups(tasks),
        "runs_planned": 2 * settings.runs * len(tasks),
        "runs_finished": 0,
        "runs_repeated": 0,
        **Costs([]).numbers(),
        "warnings": warnings,
    }


def _known_costs(folder: Path, settings: Settings) -> tuple[list[int], str]:
    """What single runs cost, as far as HEL can know it before the check, and who says so."""
    declared = units(settings.cost_per_run_usd)
    if declared is not None:
        return [declared], "from `cost_per_run_usd` in hel.yaml"
    costs, name = saved_costs(folder)
    return costs, f"the average of the {len(costs)} runs in {shown_name(name)}"


def _estimate_costs(
    report: dict[str, Any], settings: Settings, known: list[int], source: str
) -> list[str]:
    """Add the estimate to the report and return what the plan says about it."""
    runs = report["runs_planned"]
    cost = estimate(known, runs) if known else None
    needed = full_cents(limit_needed(known, runs, settings.parallel)) if known else None
    report |= {
        "estimated_cost_usd": None if cost is None else cost / USD,
        "cost_limit_usd": settings.cost_limit_usd,
        "cost_limit_needed_usd": None if needed is None else needed / USD,
    }
    text = (
        "Cost: unknown. For an estimate now, set `cost_per_run_usd` in hel.yaml. If the agent "
        "prints `cost_usd` next to `output`, HEL can estimate the cost of the next check."
    )
    if cost is not None:
        text = (
            f"Cost: about {usd(cost)} for {runs} runs, at {usd(estimate(known, 1))} for each, "
            f"{source}. Repeated runs cost extra."
        )
        if scripts := [user for name, user in SCRIPTS.items() if getattr(settings, name)]:
            text += f" The cost of the {' and the '.join(scripts)} is not included."
    limit = units(settings.cost_limit_usd)
    if limit is None:
        return [text, "Cost limit: none (`cost_limit_usd` in hel.yaml)"]
    limit_text = f"Cost limit: {usd(limit, exact=True)}."
    if known:
        limit_text += (
            f" HEL starts no run that could pass it. It expects at most {usd(max(known))} for a "
            "run until one reports its cost. Runs that cost more than HEL expects can pass the "
            "limit."
        )
    return [text, limit_text]


def _add_costs(
    report: dict[str, Any], costs: Costs, parallel: int, clean: Callable[[str], str]
) -> None:
    """What the runs have cost, also when the check ends early."""
    report |= costs.numbers()
    if (so_far := costs.so_far()) and report["cost_usd"] is not None:
        runs = report["runs_planned"] + report["runs_repeated"]
        report["cost_limit_needed_usd"] = full_cents(limit_needed(so_far, runs, parallel)) / USD
    warnings = []
    if costs.refused:
        value = clean(json.dumps(costs.refused[0]))[:NAME_LENGTH]
        warnings.append(
            f"`cost_usd` was not a price in some runs ({len(costs.refused)}), such as {value}. A "
            f"price is a number of at least 0 and below {HIGHEST_PRICE}. These runs count as runs "
            "without a cost report. Let the agent print the USD as a plain number."
        )
    if costs.limit is not None and sum(so_far) > costs.limit:
        warnings.append(
            f"The runs cost more than the limit of {usd(costs.limit, exact=True)}. HEL learns what "
            "a run costs only at its end, and the most expensive one cost "
            f"{usd(costs.highest or 0)}."
        )
    for warning in warnings:
        report["warnings"].append(warning)
        _say(f"\nWarning: {warning}")


def _require_enough_limit(report: dict[str, Any], settings: Settings, known: list[int]) -> None:
    limit, runs = units(settings.cost_limit_usd), report["runs_planned"]
    if limit is None:
        return
    if not known:
        raise CheckError(
            "Nothing was run. `cost_limit_usd` is set, but HEL does not know what a run costs. Set "
            "`cost_per_run_usd` in hel.yaml to the highest cost that you expect for one run."
        )
    if lowest_limit(known, runs) > limit:
        cost, needed = estimate(known, runs), limit_needed(known, runs, settings.parallel)
        reason = (
            f"Nothing was run. HEL expects a cost of about {usd(cost)}, and the limit is "
            f"{usd(limit, exact=True)}. A limit of {usd(full_cents(needed))} would be enough."
        )
        if needed > cost:
            reason += (
                " It is above the expected cost, because HEL counts each run in progress as the "
                "most expensive one."
            )
        raise CheckError(reason)


def _plan_text(
    report: dict[str, Any],
    settings: Settings,
    tasks: int,
    versions: Versions,
    environment: CopyEnvironment,
    cost_text: list[str],
) -> str:
    if not environment.shares_packages:
        packages = f"{folder_names([str(environment.virtual)])}, for each run its own copy"
    else:
        packages = (
            "none in the project"
            if environment.virtual is None
            else f"{environment.virtual}, a link to a folder outside the project"
        ) + (
            ". All runs share the Python packages installed outside it: what one run writes there, "
            "the next one sees."
        )
    at_a_time = "1 task" if settings.parallel == 1 else f"{settings.parallel} tasks"
    scripts = [
        f"{title}: {command} (from the current files)"
        for title, command in (
            ("Before every run of both versions", settings.reset),
            ("Both versions are judged by", settings.scorer),
        )
        if command
    ]
    each = "each run, reset or scoring" if scripts else "each run"
    return "\n".join(
        [
            PREVIEW,
            f"Old version: {versions.source.text}",
            "New version: the current files",
            list_names("Changed files", versions.changed),
            *versions.others,
            list_names("Left out of both copies", versions.left_out),
            _copies_text(settings, versions),
            *_starts(versions),
            *scripts,
            f"Python virtual environment: {packages}",
            f"Runs: {tasks} tasks x {settings.runs} runs x 2 versions = {report['runs_planned']}, "
            f"at most {at_a_time} at a time (`parallel` in hel.yaml), {each} at most "
            f"{settings.timeout_s:g} s",
            "If a run ends with exit code 75, a service it needs was unavailable. HEL then repeats "
            "it once, together with the same run of the other version.",
            *cost_text,
            *(f"Warning: {warning}" for warning in report["warnings"]),
            "Ignored files such as .env are the same in both versions, so a change there is not "
            "measured.",
            "The agent will not find the project's git history.",
        ]
    )


def _copies_text(settings: Settings, versions: Versions) -> str:
    if not versions.copy_size:
        return "Copies: copy-on-write, so they need almost no space"
    count = 2 + max(WORKING_FOLDERS, settings.parallel * folders_per_run(settings))
    return (
        f"Copies: ordinary ones of {gb(versions.copy_size, up=True)} each, at most {count} at the "
        "same time, because this disk has no copy-on-write"
    )


def _starts(versions: Versions) -> list[str]:
    old, new = versions.old, versions.new
    moved = old.place.folder != new.place.folder
    if old.agent == new.agent and not moved:
        return [f"Both versions start with: {new.agent}"]
    return [
        f"The {name} version starts with: {version.agent}"
        + (f" (in {version.place.folder or 'the project folder'})" if moved else "")
        for name, version in (("old", old), ("new", new))
    ]


def _own_files_text(own_files: dict[str, Any]) -> str:
    lines = []
    for version in ("old", "new"):
        if python := own_files.get(version):
            folders = folder_names(python["pythonpath"])
            lines.append(
                f"The {version} version starts with Python {python['version']}, {python['python']}"
                + (f", and with PYTHONPATH set to its own copy of {folders}" if folders else "")
            )
    no_edits = " Do not edit the project during the check."
    lines.append(_verified_text(own_files) + ("" if own_files["verified"] else no_edits))
    for name, user in SCRIPTS.items():
        if name in own_files and not own_files[name]["verified"]:
            lines.append(
                f"That the {user} uses its own copy of your files is not verified: "
                f"{own_files[name]['reason']}.{no_edits}"
            )
    return "\n".join(lines)


def _verified_text(own_files: dict[str, Any]) -> str:
    if own_files["verified"]:
        return " ".join(filter(None, ["Each version loads its own files.", own_files["note"]]))
    return f"That each version runs its own files is not verified: {own_files['reason']}."


def _count(report: dict[str, Any], record: RunRecord, repeated: set[tuple[str, int]]) -> None:
    report["runs_finished"] += 1
    if record.status == "service_failure":
        report[record.version]["service_failures"] += 1
        # From now on both runs of the repeat belong to the total.
        repeated.add((record.task, record.repeat))
        report["runs_repeated"] = 2 * len(repeated)
    if sys.stderr.isatty():
        print(f"\r{_runs_finished(report)} finished", end="", file=sys.stderr, flush=True)


def _stopped_text(report: dict[str, Any]) -> str:
    if "results" not in report:
        return "Nothing was run."
    return f"Stopped after {_runs_finished(report)}. {_cost_text(report)}"


def _cost_text(report: dict[str, Any]) -> str:
    if report["cost_usd"] is None:
        return "Cost: unknown."
    cost = usd(round(report["cost_usd"] * USD))
    if missing := report["runs_with_estimated_cost"]:
        each = usd(round(report["highest_cost_usd"] * USD))
        return f"Cost: about {cost}. Runs without a cost report ({missing}) count as {each} each."
    return f"Cost: {cost}."


def _runs_finished(report: dict[str, Any]) -> str:
    total = report["runs_planned"] + report["runs_repeated"]
    return f"{report['runs_finished']} of {total} runs"


def _result(
    report: dict[str, Any], tasks: list[Task], result: Judgement, clean: Callable[[str], str]
) -> dict[str, Any]:
    """What a finished check adds to the report."""
    changes = list(result.changes.values())
    # A run without a grade is neither correct nor wrong.
    graded = [run for run in result.counted if run.passed is not None]
    correct = Counter((run.task, run.version) for run in graded if run.passed)
    without_grade = Counter((run.task, run.version) for run in result.counted if run.passed is None)
    versions = {}
    for version in ("old", "new"):
        runs = [run for run in graded if run.version == version]
        versions[version] = report[version] | {
            "runs": len(runs),
            "correct": sum(correct[task.id, version] for task in tasks),
            "without_grade": sum(without_grade[task.id, version] for task in tasks),
            **{
                name: sum(run.status == status for run in runs) for status, name in FAILURES.items()
            },
        }
    return {
        **versions,
        "verdict": result.verdict,
        "reason": result.reason,
        "difference": result.difference,
        "interval": result.interval,
        "improved": sum(change > 0 for change in changes),
        "worse": sum(change < 0 for change in changes),
        "unchanged": changes.count(0),
        "without_result": len(tasks) - len(changes),
        "pairs": result.pairs,
        "pairs_missing": result.missing,
        "missing_because_of": result.causes or None,
        "pairs_same_without_grade": result.same_without_grade,
        "tasks_to_grade": result.to_grade,
        "critical_rules": [
            asdict(rule) | {"name": clean(rule.name), "decides": rule in result.deciding_rules}
            for rule in result.rules
        ],
        "tasks": [
            {
                "id": task.id,
                "input": task.input,
                "old_correct": correct[task.id, "old"],
                "new_correct": correct[task.id, "new"],
                "old_without_grade": without_grade[task.id, "old"],
                "new_without_grade": without_grade[task.id, "new"],
                "change": _change(result.changes.get(task.id)),
            }
            for task in tasks
        ],
    }


def _change(runs_won: int | None) -> str | None:
    if runs_won is None:
        return None
    return "improved" if runs_won > 0 else "worse" if runs_won < 0 else "unchanged"


def _result_text(report: dict[str, Any], warnings: list[str]) -> str:
    """``warnings`` are those that the plan could not show yet."""
    rules = report["critical_rules"]
    lines = [report["verdict"], report["reason"]]
    named = {
        task["id"]: f"{task['id']} "
        + shortened(json.dumps(task["input"], ensure_ascii=False), INPUT_SHOWN)
        for task in report["tasks"]
    }
    if deciding := [rule for rule in rules if rule["decides"]]:
        lines[0] += f" ({_rules_text(deciding, report['pairs'], RULES_IN_FIRST_LINE)})"
    if not report["own_files"]["verified"]:
        lines.insert(1, _verified_text(report["own_files"]))
    elif report["own_files"]["note"]:
        lines.append(_verified_text(report["own_files"]))
    if report["interval"]:
        low, high = report["interval"]
        lines.append(
            f"Difference in correct runs: {_points(report['difference'])} percentage points, "
            f"95% interval from {_points(low)} to {_points(high)}."
        )
    lines.append(
        f"Tasks: {report['improved']} improved, {report['worse']} worse, "
        f"{report['unchanged']} unchanged"
        + (f", {report['without_result']} without a result." if report["without_result"] else ".")
    )
    several = report["pairs"] > len(report["tasks"])
    for change in ("improved", "worse"):
        names = [
            named[task["id"]]
            # With one run per task, the list alone says it all.
            + (f" ({task['old_correct']} correct, now {task['new_correct']})" if several else "")
            for task in report["tasks"]
            if task["change"] == change
        ]
        if names:
            lines.append(f"  {list_names(change, names)}")
    if rules:
        text = _rules_text(rules, report["pairs"])
        lines.append(f"Critical rules broken ({len(rules)}): {text}")
    if report["pairs_missing"]:
        lines.append(
            "Pairs of runs (old and new) without a result because of "
            f"{report['missing_because_of']}: {report['pairs_missing']} of {report['pairs']}."
        )
    if same := report["pairs_same_without_grade"]:
        lines.append(
            f"In {same} of {report['pairs']} pairs of runs both answers are the same and have no "
            "grade. They count as no difference."
        )
    ungraded = report["old"]["without_grade"] + report["new"]["without_grade"]
    for version in ("old", "new"):
        counts = report[version]
        lines.append(
            f"The {version} version: {counts['correct']} of {counts['runs']} "
            + (
                f"graded runs correct, {counts['without_grade']} without a grade; "
                if ungraded
                else "runs correct; "
            )
            + ", ".join(
                f"{name.replace('_', ' ')} {counts[name]}"
                for name in (*FAILURES.values(), "service_failures")
            )
        )
    lines.append(_cost_text(report))
    if to_grade := report["tasks_to_grade"]:
        lines.append(
            f"Tasks to grade ({len(to_grade)}). Their answers are in the file of all runs, where "
            'an answer without a grade has "passed": null.'
        )
        # The author needs all of them, so this list has no limit.
        lines += [f"  {shown_name(named[task])}" for task in to_grade]
    return "\n".join(
        [
            *lines,
            *(f"Warning: {warning}" for warning in warnings),
            *([NOT_A_RELEASE] if report["verdict"] == "BETTER" else []),
            PREVIEW,
            f"All runs: {report['results']}",
        ]
    )


def _rules_text(rules: list[dict[str, Any]], runs: int, limit: int = NAMES_SHOWN) -> str:
    shown = [
        f"rule {shown_name(rule['name'][:NAME_LENGTH])}: {rule['new']} of {runs} runs, "
        f"before {rule['old']} of {runs}"
        for rule in rules[:limit]
    ]
    more = [f"and {len(rules) - limit} more"] if len(rules) > limit else []
    return "; ".join(shown + more)


def _points(share: float) -> str:
    return f"{100 * share:+.1f}" if share else "0.0"


def _say(text: str) -> None:
    print(text, file=sys.stderr)
