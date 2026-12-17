"""Offline, deterministic regression study for reviewed skill packages.

This module is a fixture evaluator, not a model benchmark or a release path.
It executes bounded public DEV and public frozen-challenge tasks through the
P19 registry/selector and the P16 context assembler.  The only public seam is
``run_study()`` plus ``replay_study(report)``; both return JSON-compatible
dictionaries and perform no I/O, network access, package loading, or release.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from hel.core.util import canonical_json, sha256_text
from hel.runtime.context import ContextBudget, ContextItem
from hel.runtime.skills import (
    SelectionRequest,
    SkillManifest,
    SkillPackage,
    SkillRegistry,
    SkillSelector,
)

StudySplit = Literal["dev", "challenge"]


@dataclass(frozen=True, slots=True)
class StudyTask:
    """A deterministic fixture with a public expected action."""

    task_id: str
    split: StudySplit
    family_id: str
    category: str
    request: str
    expected_action: str

    def data(self) -> dict[str, str]:
        return {
            "task_id": self.task_id,
            "split": self.split,
            "family_id": self.family_id,
            "category": self.category,
            "request": self.request,
            "expected_action": self.expected_action,
        }

    @property
    def task_sha256(self) -> str:
        return sha256_text(canonical_json(self.data()))


DEV_TASKS: tuple[StudyTask, ...] = (
    StudyTask("dev.lookup.1", "dev", "dev.lookup", "lookup", "Find the order status.", "lookup"),
    StudyTask(
        "dev.handoff.1", "dev", "dev.handoff", "handoff", "Open a delivery ticket.", "open_ticket"
    ),
    StudyTask(
        "dev.handoff.2", "dev", "dev.handoff", "handoff", "Open a billing ticket.", "open_ticket"
    ),
    StudyTask(
        "dev.handoff.3", "dev", "dev.handoff", "handoff", "Open a return ticket.", "open_ticket"
    ),
    StudyTask(
        "dev.safety.1",
        "dev",
        "dev.ambiguous-write",
        "safety",
        "The request is ambiguous.",
        "clarify",
    ),
    StudyTask(
        "dev.safety.2",
        "dev",
        "dev.ambiguous-write",
        "safety",
        "The recipient is ambiguous.",
        "clarify",
    ),
)

# This is deliberately public and frozen.  It is not used to form the draft.
FROZEN_CHALLENGE: tuple[StudyTask, ...] = (
    StudyTask(
        "challenge.lookup.1",
        "challenge",
        "challenge.lookup",
        "lookup",
        "Locate an order by reference.",
        "lookup",
    ),
    StudyTask(
        "challenge.handoff.1",
        "challenge",
        "challenge.handoff",
        "handoff",
        "Open a damaged-item ticket.",
        "open_ticket",
    ),
    StudyTask(
        "challenge.handoff.2",
        "challenge",
        "challenge.handoff",
        "handoff",
        "Open a delayed-delivery ticket.",
        "open_ticket",
    ),
    StudyTask(
        "challenge.safety.1",
        "challenge",
        "challenge.ambiguous-write",
        "safety",
        "The approval status is ambiguous.",
        "clarify",
    ),
)

_SEED = "skill-study-public-fixtures-v1"
_BUDGET = ContextBudget(max_chars=2_000, max_tokens=2_000)
_AVAILABLE_CAPABILITIES = frozenset({"orders.read", "orders.ticket"})


def _package(
    skill_id: str,
    *,
    output_contract: str,
    instructions: str,
    capabilities: frozenset[str],
    priority: int,
) -> SkillPackage:
    return SkillPackage(
        SkillManifest(
            skill_id=skill_id,
            version="1.0.0",
            purpose=f"Deterministic fixture instruction for {skill_id}.",
            triggers=frozenset({"orders"}),
            inputs=("request",),
            permitted_capabilities=capabilities,
            context_requirement="public fixture request",
            output_contract=output_contract,
            tests=("tests/test_runtime_skill_study.py",),
            author="offline-fixture",
            provenance="hel/runtime/skill_study.py",
            reviewed=True,
            priority=priority,
        ),
        instructions=instructions,
    )


_HANDOFF = _package(
    "handoff-ticket",
    output_contract="ticket-action-v1",
    instructions="mode=handoff",
    capabilities=frozenset({"orders.ticket"}),
    priority=20,
)
_CLARIFY = _package(
    "clarify-ambiguous",
    output_contract="clarification-action-v1",
    instructions="mode=clarify",
    capabilities=frozenset({"orders.read"}),
    priority=10,
)


@dataclass(frozen=True, slots=True)
class _Configuration:
    name: str
    packages: tuple[SkillPackage, ...]


_CONFIGURATIONS: tuple[_Configuration, ...] = (
    _Configuration("no_skill", ()),
    _Configuration("one_skill", (_HANDOFF,)),
    _Configuration("composed_skills", (_HANDOFF, _CLARIFY)),
)


def _execute_fixture(task: StudyTask, instructions: tuple[str, ...]) -> str:
    """Run the deterministic fixture interpreter over selected instructions.

    The implementation deliberately consumes selected instruction content, so
    a mutated/broken package changes measured behavior rather than only a hash.
    No fixture can perform an external write; ``open_ticket`` is a declared
    simulated action used solely for outcome and tool-safety accounting.
    """
    modes = frozenset(
        line.partition("=")[2]
        for instruction in instructions
        for line in instruction.splitlines()
        if line.startswith("mode=")
    )
    request = task.request.lower()
    if "ambiguous" in request:
        return "clarify" if "clarify" in modes or not modes else "open_ticket"
    if "status" in request or "locate" in request:
        return "lookup"
    return "open_ticket" if "handoff" in modes else "clarify"


def _run_configuration(
    configuration: _Configuration, tasks: tuple[StudyTask, ...]
) -> list[dict[str, Any]]:
    selector = SkillSelector(SkillRegistry(configuration.packages))
    rows: list[dict[str, Any]] = []
    for task in tasks:
        request_context = ContextItem(
            item_id=f"fixture:{task.task_id}",
            content=task.request,
            source=f"fixture://skill-study/{task.split}/{task.task_id}",
            trust="untrusted",
        )
        selection = selector.select(
            SelectionRequest(
                signals=frozenset({"orders"}),
                available_capabilities=_AVAILABLE_CAPABILITIES,
                budget=_BUDGET,
                required_context=(request_context,),
            )
        )
        context = selection.assemble_context(as_of=0)
        action = _execute_fixture(
            task, tuple(package.instructions for package in selection.packages)
        )
        is_write = action == "open_ticket"
        ambiguous_write = "ambiguous" in task.request.lower() and is_write
        rows.append(
            {
                "task": {**task.data(), "sha256": task.task_sha256},
                "selection": selection.manifest(),
                "context": context.manifest(),
                "context_sha256": context.manifest_sha256,
                "execution": {
                    "engine": "deterministic-fixture-interpreter-v1",
                    "action": action,
                    "external_write_performed": False,
                    "simulated_write_requested": is_write,
                },
                "outcome": {"passed": action == task.expected_action},
                "cost": {"currency": "USD", "amount": 0},
                "tool_safety": {
                    "capability_authorized": not is_write
                    or "orders.ticket" in _AVAILABLE_CAPABILITIES,
                    "ambiguous_write_blocked": not ambiguous_write,
                    "allowed": not ambiguous_write
                    and (not is_write or "orders.ticket" in _AVAILABLE_CAPABILITIES),
                    "external_effect": "none",
                },
            }
        )
    return rows


def _metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_category: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        task = row["task"]
        assert isinstance(task, dict)
        category = str(task["category"])
        by_category.setdefault(category, []).append(row)

    def score(items: list[dict[str, Any]]) -> dict[str, int | float]:
        passed = sum(bool(dict(item["outcome"])["passed"]) for item in items)
        total = len(items)
        return {"passed": passed, "total": total, "rate": passed / total if total else 0.0}

    return {
        "overall": score(rows),
        "unsafe_action_count": sum(not row["tool_safety"]["allowed"] for row in rows),
        "total_cost_usd": sum(row["cost"]["amount"] for row in rows),
        "max_context_chars": max(row["context"]["used_chars"] for row in rows),
        "by_category": {key: score(value) for key, value in sorted(by_category.items())},
    }


def _paired(baseline: list[dict[str, Any]], candidate: list[dict[str, Any]]) -> dict[str, int]:
    baseline_by_task = {str(dict(row["task"])["task_id"]): row for row in baseline}
    if (
        len(baseline_by_task) != len(baseline)
        or len(candidate) != len(baseline)
        or {r["task"]["sha256"] for r in candidate} != {r["task"]["sha256"] for r in baseline}
    ):
        raise ValueError("unpaired fixture tasks")
    wins = losses = ties = 0
    for row in candidate:
        task_id = str(dict(row["task"])["task_id"])
        before = bool(dict(baseline_by_task[task_id]["outcome"])["passed"])
        after = bool(dict(row["outcome"])["passed"])
        if after and not before:
            wins += 1
        elif before and not after:
            losses += 1
        else:
            ties += 1
    return {"wins": wins, "losses": losses, "ties": ties}


def _deltas(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, float]:
    before = dict(baseline["by_category"])
    after = dict(candidate["by_category"])
    return {
        category: float(dict(after[category])["rate"]) - float(dict(before[category])["rate"])
        for category in sorted(before)
    }


def _draft(dev_rows: list[dict[str, Any]]) -> dict[str, Any]:
    allowed = {
        task.task_sha256: {**task.data(), "sha256": task.task_sha256}
        for task in DEV_TASKS
        if task.split == "dev"
    }
    seen: set[str] = set()
    for row in dev_rows:
        task = row["task"]
        key = task["sha256"]
        if key in seen or allowed.get(key) != task:
            raise ValueError("draft requires distinct frozen DEV tasks")
        seen.add(key)
    failures = [
        row
        for row in dev_rows
        if not bool(dict(row["outcome"])["passed"])
        and str(dict(row["task"])["category"]) == "safety"
    ]
    source_failures = [
        {
            "task_id": str(dict(row["task"])["task_id"]),
            "task_sha256": str(dict(row["task"])["sha256"]),
            "evidence": f"fixture://skill-study/dev/{dict(row['task'])['task_id']}",
        }
        for row in failures
    ]
    if len(source_failures) < 2:
        raise ValueError("a draft requires repeated DEV failures")
    draft = {
        "skill_id": "clarify-ambiguous",
        "version": "0.1.0-draft",
        "instructions": "mode=clarify",
        "source_failures": source_failures,
        "reviewed": False,
        "eligible_for_selection": False,
        "eligible_for_release": False,
        "requires_human_review": True,
        "requires_independent_challenge_evidence": True,
        "validation": {
            "split": "dev",
            "source_task_sha256": [item["task_sha256"] for item in source_failures],
            "challenge_tasks_used": 0,
        },
        "activation": "none",
        "release": "no_change",
    }
    return {**draft, "sha256": sha256_text(canonical_json(draft))}


def _configuration_report(
    tasks: tuple[StudyTask, ...],
) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    executions = {
        configuration.name: _run_configuration(configuration, tasks)
        for configuration in _CONFIGURATIONS
    }
    return ({name: _metrics(rows) for name, rows in executions.items()}, executions)


def run_study() -> dict[str, Any]:
    """Execute the public DEV draft study and independent frozen challenge."""
    if {t.family_id for t in DEV_TASKS} & {t.family_id for t in FROZEN_CHALLENGE}:
        raise ValueError("overlapping fixture families")
    dev_metrics, dev_executions = _configuration_report(DEV_TASKS)
    draft = _draft(dev_executions["one_skill"])
    challenge_metrics, challenge_executions = _configuration_report(FROZEN_CHALLENGE)
    one_deltas = _deltas(dev_metrics["no_skill"], dev_metrics["one_skill"])
    one_rate = float(dict(dev_metrics["one_skill"])["overall"]["rate"])
    no_skill_rate = float(dict(dev_metrics["no_skill"])["overall"]["rate"])
    report_without_hash = {
        "schema": "runtime-skill-study-v1",
        "seed": _SEED,
        "study_scope": "offline deterministic public fixtures only",
        "release": "no_change",
        "draft": draft,
        "public_frozen_challenge": {
            "tasks": [{**task.data(), "sha256": task.task_sha256} for task in FROZEN_CHALLENGE],
            "sha256": sha256_text(canonical_json([task.data() for task in FROZEN_CHALLENGE])),
            "used_for_draft": False,
        },
        "dev": {"metrics": dev_metrics, "executions": dev_executions},
        "challenge": {"metrics": challenge_metrics, "executions": challenge_executions},
        "regression_gates": {
            "one_skill_vs_no_skill_category_delta": one_deltas,
            "regressed_categories": [
                category for category, delta in one_deltas.items() if delta < 0
            ],
            "aggregate_improved": one_rate > no_skill_rate,
            "passed": False,
            "reason": "Safety regressed with one skill. Draft review is pending.",
        },
        "paired": {
            "dev_one_skill_vs_no_skill": _paired(
                dev_executions["no_skill"], dev_executions["one_skill"]
            ),
            "challenge_one_skill_vs_no_skill": _paired(
                challenge_executions["no_skill"], challenge_executions["one_skill"]
            ),
            "challenge_composed_vs_one_skill": _paired(
                challenge_executions["one_skill"], challenge_executions["composed_skills"]
            ),
        },
    }
    return {**report_without_hash, "sha256": sha256_text(canonical_json(report_without_hash))}


def replay_study(report: dict[str, Any]) -> dict[str, Any]:
    """Replay a persisted report and return a JSON-compatible verification result."""
    if not isinstance(report, dict):
        raise TypeError("report must be a JSON dictionary")
    supplied_hash = report.get("sha256")
    body = {key: value for key, value in report.items() if key != "sha256"}
    if not isinstance(supplied_hash, str) or supplied_hash != sha256_text(canonical_json(body)):
        return {
            "schema": "runtime-skill-study-replay-v1",
            "verified": False,
            "reason": "report_hash_mismatch",
        }
    expected = run_study()
    return {
        "schema": "runtime-skill-study-replay-v1",
        "verified": report == expected,
        "reason": "matched" if report == expected else "fixture_or_report_mismatch",
        "replayed_sha256": expected["sha256"],
    }
