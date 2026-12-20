"""Release service: sealed holdout check, reviewable PR body, promote, rollback.

Nothing here deploys anything. ``approve`` copies the reviewed candidate into the
working tree for a human to commit; ``rollback`` restores the previous champion.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel

from hel.control.policy import GatePolicy, Objective, SelectionGate
from hel.core.adapter import get_adapter
from hel.core.harness import Harness, HarnessError, load_harness, snapshot_harness
from hel.core.types import PairedReport, Proposal, SelectionDecision
from hel.core.util import artifact_root, read_json, short_id, write_json
from hel.evaluation import report as report_io
from hel.evaluation.datasets import TRUSTED_ENV
from hel.evolution import registry
from hel.evolution.objectives import describe_gain
from hel.evolution.patcher import unified_diff
from hel.evolution.selection import constraint_violations, evidence_gaps


class ReleaseError(RuntimeError):
    pass


class ReleaseRecord(BaseModel):
    release_id: str
    dataset_id: str
    baseline_sha: str
    candidate_sha: str
    objectives: tuple[Objective, ...] = ("quality",)
    holdout: PairedReport
    passed: bool
    reasons: list[str]
    queries_used: int
    queries_budget: int
    status: str
    reviewer: str | None = None
    target: str | None = None


def release_dir(release_id: str) -> Path:
    return artifact_root() / "releases" / release_id


def load_release(release_id: str) -> ReleaseRecord:
    path = release_dir(release_id) / "release.json"
    if not path.is_file():
        raise ReleaseError(f"unknown release {release_id!r}")
    return ReleaseRecord.model_validate(read_json(path))


def release_target(record: ReleaseRecord) -> Path:
    """The harness directory a release was applied to by ``approve``."""
    if record.target is None:
        raise ReleaseError(f"release {record.release_id} was never applied to a harness")
    return Path(record.target).resolve()


def check_live(record: ReleaseRecord, target: Path | None = None) -> Path:
    """Refuse unless ``target`` holds exactly the harness this release promoted.

    Rollback and the shadow stage act only on a harness that a known release put in
    place, and only while it is still there unchanged. ``target`` defaults to the
    directory the release was applied to. Returns that directory.
    """
    if record.status != "CHAMPION":
        raise ReleaseError(
            f"release {record.release_id} is {record.status}, not a promoted CHAMPION"
        )
    target = target or release_target(record)
    if target.resolve() != release_target(record):
        raise ReleaseError(
            f"release {record.release_id} was applied to {record.target}, not to {target}"
        )
    current = load_harness(target).sha
    if current != record.candidate_sha:
        raise ReleaseError(
            f"{target} holds sha256:{current[:12]}, not sha256:{record.candidate_sha[:12]} "
            f"promoted by release {record.release_id}"
        )
    return target.resolve()


def lineage(baseline_sha: str, candidate_sha: str, dataset_id: str) -> list[dict[str, Any]]:
    """Walk selection decisions back from the candidate to the baseline."""
    decisions: dict[str, tuple[Path, SelectionDecision]] = {}
    for path in sorted((artifact_root() / "rounds").glob("*/decision.json")):
        config = path.with_name("config.json")
        if not config.is_file():
            continue
        selection = read_json(config).get("config", {}).get("selection", {})
        if selection.get("id") != dataset_id or selection.get("split") != "selection":
            continue
        decision = SelectionDecision.model_validate(read_json(path))
        if decision.winner_sha:
            decisions[decision.winner_sha] = (path.parent, decision)
    chain: list[dict[str, Any]] = []
    sha = candidate_sha
    while sha != baseline_sha and sha in decisions:
        directory, decision = decisions.pop(sha)
        proposal = Proposal.model_validate(
            read_json(directory / "proposals" / f"{decision.winner_proposal_id}.json")
        )
        verdict = next(v for v in decision.verdicts if v.proposal_id == proposal.proposal_id)
        if not verdict.eligible or verdict.candidate_sha != sha or not verdict.experiment_id:
            return []
        chain.insert(0, {"round_dir": directory, "proposal": proposal, "verdict": verdict})
        sha = decision.champion_sha
    return chain if sha == baseline_sha else []


def _release_goals(
    candidate_sha: str, dataset_id: str, policy: SelectionGate
) -> list[SelectionGate]:
    """A fresh CLI process must not silently revert an economic win to quality only."""
    objectives = {
        event["objective"]
        for event in registry.history(candidate_sha)
        if event["status"] == "SELECTED"
        and event.get("dataset_id") == dataset_id
        and "objective" in event
    }
    if policy.objective != "quality" or not objectives:
        objectives.add(policy.objective)
    return [
        SelectionGate.model_validate({**policy.model_dump(), "objective": goal})
        for goal in sorted(objectives)
    ]


def _checked_snapshot(sha: str) -> Harness:
    """A snapshot directory name alone is insufficient evidence of its contents."""
    try:
        stored = load_harness(artifact_root() / "harnesses" / sha)
    except (OSError, HarnessError) as exc:
        raise ReleaseError(f"cannot load snapshot {sha[:12]}") from exc
    if stored.sha != sha:
        raise ReleaseError(f"snapshot {sha[:12]} has changed")
    return stored


def _check_mutations(baseline: Harness, candidate: Harness) -> None:
    # A release can combine several rounds or come from a manually edited directory.
    changed = {
        path
        for path in baseline.files.keys() | candidate.files.keys()
        if baseline.files.get(path) != candidate.files.get(path)
    }
    if changed.difference(baseline.manifest.allowed_mutations):
        raise ReleaseError("release changes files outside the baseline's allowed_mutations")


def request_release(
    baseline: Harness, candidate: Harness, dataset_id: str, gate: GatePolicy
) -> ReleaseRecord:
    """Run the sealed check in a separate trusted process and record the outcome."""
    for harness in (baseline, candidate):
        snapshot_harness(harness)
    baseline, candidate = _checked_snapshot(baseline.sha), _checked_snapshot(candidate.sha)
    _check_mutations(baseline, candidate)
    errors = get_adapter(baseline.manifest.adapter).validate(candidate)
    if errors:
        raise ReleaseError("static validation failed: " + "; ".join(errors))
    goals = _release_goals(candidate.sha, dataset_id, gate.selection)
    env = {**os.environ, TRUSTED_ENV: "1"}
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "hel.control.sealed_runner",
            "--dataset",
            dataset_id,
            "--baseline",
            str(baseline.root),
            "--candidate",
            str(candidate.root),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        raise ReleaseError(proc.stderr.strip() or "sealed runner failed")
    payload = json.loads(proc.stdout)
    report = PairedReport.model_validate(payload["report"])
    if (
        report.baseline_sha != baseline.sha
        or report.candidate_sha != candidate.sha
        or report.dataset.get("id") != dataset_id
        or report.dataset.get("split") != "sealed"
        or report != report_io.aggregate_only(report)
    ):
        raise ReleaseError("unexpected holdout report for this release")

    reasons: list[str] = []
    for goal in goals:
        reasons.extend(constraint_violations(report, goal))
        if goal.objective != "quality":
            reasons.extend(evidence_gaps(report, goal))
    reasons = list(dict.fromkeys(reasons))
    if report.delta_pp < gate.release.min_holdout_delta_pp:
        reasons.append(
            f"holdout delta {report.delta_pp:+.2f} pp is below "
            f"{gate.release.min_holdout_delta_pp:+.2f} pp"
        )
    record = ReleaseRecord(
        # The ledger counts pairs. Each review has its own lifecycle and rollback target.
        release_id=short_id(
            "rel", baseline.sha, candidate.sha, report.dataset["checksum"], uuid4().hex
        ),
        dataset_id=dataset_id,
        baseline_sha=baseline.sha,
        candidate_sha=candidate.sha,
        objectives=tuple(goal.objective for goal in goals),
        holdout=report,
        passed=not reasons,
        reasons=reasons,
        queries_used=payload["queries_used"],
        queries_budget=payload["queries_budget"],
        status="RELEASE_READY" if not reasons else "REJECTED_HOLDOUT",
    )
    directory = release_dir(record.release_id)
    write_json(directory / "release.json", record.model_dump())
    (directory / "holdout_report.md").write_text(
        report_io.markdown(report, "Sealed holdout (aggregates only)")
    )
    diff, _ = unified_diff(
        baseline,
        {
            rel: candidate.files[rel]
            for rel in candidate.files
            if candidate.files[rel] != baseline.files.get(rel)
        },
    )
    (directory / "patch.diff").write_text(diff)
    (directory / "PR_BODY.md").write_text(pr_body(record, baseline, candidate, diff))
    registry.record(
        candidate.sha,
        "RELEASE_READY" if record.passed else "REJECTED",
        release_id=record.release_id,
        stage="sealed_holdout",
        reasons=reasons,
    )
    return record


def pr_body(record: ReleaseRecord, baseline: Harness, candidate: Harness, diff: str) -> str:
    h = record.holdout
    chain = lineage(baseline.sha, candidate.sha, record.dataset_id)
    lines = [
        f"## Harness improvement: `{baseline.short_sha}` -> `{candidate.short_sha}`",
        "",
        f"Release record `{record.release_id}` for `{baseline.manifest.harness_id}`.",
        "",
    ]
    for step in chain:
        p: Proposal = step["proposal"]
        v = step["verdict"]
        lines += [
            f"### Change: {p.mechanism} (`{p.proposal_id}`)",
            "",
            f"- **Target failure:** `{p.predicted_effect.target_failure}`",
            f"- **Evidence traces:** {', '.join(p.evidence_trace_ids[:5])}",
            f"- **Hypothesis:** {p.hypothesis}",
            f"- **Predicted before testing:** {p.predicted_effect.expected_delta_pp:+.1f} pp",
            f"- **Observed on SELECTION:** {v.selection_delta_pp:+.2f} pp, 95% CI "
            f"[{v.selection_ci95_pp[0]:+.2f}, {v.selection_ci95_pp[1]:+.2f}] pp, "
            f"cost {v.cost_multiplier:.2f}x (experiment `{v.experiment_id}`)",
            f"- **Changed files:** {', '.join(p.edits)}",
            f"- **Round report:** `{step['round_dir'].relative_to(artifact_root())}/report.md`",
            "",
        ]
    if not chain:
        lines += ["_No complete selection history for this pair on this dataset._", ""]
    lines += [
        "### Sealed holdout (aggregates only)",
        *[f"- {goal} — {describe_gain(h, goal)}" for goal in record.objectives],
        "",
        f"{h.n_tasks} tasks in {h.n_families} families, {h.n_runs_per_task} run per task.",
        "",
        "| Metric | Champion | Challenger | Delta |",
        "|---|---:|---:|---:|",
        f"| Strict success | {h.success_baseline:.3f} | {h.success_candidate:.3f} "
        f"| {h.delta_pp:+.2f} pp |",
        f"| Recall@5 | {h.recall_baseline:.3f} | {h.recall_candidate:.3f} | |",
        f"| Mean cost (simulated) | 1.00x | {h.cost_multiplier:.2f}x | |",
        "",
        f"95% CI of the delta: [{h.ci95_pp[0]:+.2f}, {h.ci95_pp[1]:+.2f}] pp. "
        f"Holdout checks used: {record.queries_used}/{record.queries_budget}.",
        "",
        *([*report_io.stratum_table(h)[1:], ""] if h.per_stratum else []),
        "### Release gates",
        "",
        "- [x] Static validation and mutation allowlist",
        f"- [{'x' if chain else ' '}] Paired SELECTION with uncertainty",
        f"- [{'x' if record.passed else ' '}] Independent sealed holdout"
        + ("" if record.passed else f" — {'; '.join(record.reasons)}"),
        "- [ ] Human approval",
        "",
        f"**Rollback:** `hel release rollback {record.release_id} --target <approved-directory>` "
        f"restores `{baseline.sha[:12]}`.",
        "",
        "<details><summary>Diff</summary>",
        "",
        "```diff",
        diff.rstrip(),
        "```",
        "",
        "</details>",
        "",
    ]
    return "\n".join(lines)


def _restore(snapshot_sha: str, target: Path) -> Harness:
    source = _checked_snapshot(snapshot_sha)
    current = load_harness(target)
    _check_mutations(current, source)
    for rel in current.manifest.allowed_mutations:
        (target / rel).write_text(source.files[rel])
    result = load_harness(target)
    if result.sha != source.sha:
        raise ReleaseError("working tree differs from the snapshot outside mutable files")
    return result


def approve(release_id: str, reviewer: str, target: Path) -> Harness:
    record = load_release(release_id)
    if not record.passed:
        raise ReleaseError(f"release {release_id} did not pass the sealed holdout")
    if record.status != "RELEASE_READY":
        raise ReleaseError(f"release {release_id} is {record.status}, expected RELEASE_READY")
    if not reviewer.strip():
        raise ReleaseError("a named human reviewer is required")
    if load_harness(target).sha != record.baseline_sha:
        raise ReleaseError("target harness is not the baseline this release was checked against")
    _checked_snapshot(record.baseline_sha)  # Ensure rollback is possible before promotion.
    promoted = _restore(record.candidate_sha, target)
    write_json(
        release_dir(release_id) / "release.json",
        record.model_copy(
            update={"status": "CHAMPION", "reviewer": reviewer, "target": str(target.resolve())}
        ).model_dump(),
    )
    registry.record(promoted.sha, "CHAMPION", release_id=release_id, reviewer=reviewer)
    return promoted


def rollback(release_id: str, target: Path, reason: str, **details: Any) -> Harness:
    """Restore the champion a release replaced. ``details`` go into the registry."""
    record = load_release(release_id)
    check_live(record, target)
    restored = _restore(record.baseline_sha, target)
    write_json(
        release_dir(release_id) / "release.json",
        record.model_copy(update={"status": "ROLLED_BACK"}).model_dump(),
    )
    registry.record(
        record.candidate_sha, "ROLLED_BACK", release_id=release_id, reason=reason, **details
    )
    registry.record(restored.sha, "CHAMPION", release_id=release_id, reason="rollback")
    return restored
