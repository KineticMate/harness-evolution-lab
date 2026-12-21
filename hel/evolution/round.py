"""One evolution round and the multi-round loop.

Funnel: evidence (DEV) -> proposals -> static/security gate -> DEV smoke ->
paired SELECTION -> constraints -> evidence of improvement -> WINNER | NO_CHANGE.
The proposer never receives anything derived from SELECTION or SEALED.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from hel.control.policy import GatePolicy
from hel.control.spend import SpendLimitReached, active_ledger, ledger_scope
from hel.core.adapter import get_adapter
from hel.core.harness import Harness, snapshot_harness
from hel.core.types import (
    Attempt,
    CandidateVerdict,
    EvidencePack,
    PairedReport,
    ScoredRun,
    SelectionDecision,
)
from hel.core.util import (
    artifact_root,
    canonical_json,
    read_json,
    sha256_text,
    short_id,
    write_json,
)
from hel.evaluation import report as report_io
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate_repeats, load_spans
from hel.evaluation.statistics import percentile
from hel.evolution import registry
from hel.evolution.composition import CompositionPlan, compose_proposals
from hel.evolution.evidence import _clusters, analyze_repeats, repeat_evidence_archive
from hel.evolution.experience import (
    ExperienceScope,
    MemoryLesson,
    import_compatible_rounds,
    load_experience,
    load_lineage_experience,
    record_experience,
)
from hel.evolution.notebook import ResearchNotebook
from hel.evolution.objectives import describe_gain, dev_gain, dev_gaps, dev_preflight
from hel.evolution.operators import (
    OperatorPlan,
    ParentArchive,
    ParentDecision,
    rank_proposals,
    review_dev_playbook,
    select_parent,
)
from hel.evolution.operators import stop_reason as operator_stop_reason
from hel.evolution.patcher import Candidate, materialize
from hel.evolution.progress import ProgressWindow
from hel.evolution.proposer import Proposer, ProposerContext
from hel.evolution.recipes import ResolvedRecipe
from hel.evolution.screening import Screening, minibatch_sample, screen
from hel.evolution.selection import constraint_violations, decide, evidence_gaps

MAX_REGRESSION_EXAMPLES = 6
FULL = Screening()


def _all_scored(scored: list[ScoredRun] | list[list[ScoredRun]]) -> list[ScoredRun]:
    """Normalize legacy evidence and repeat-major evaluation results."""
    if not scored:
        return []
    first = scored[0]
    if isinstance(first, ScoredRun):
        return cast(list[ScoredRun], scored)
    repeats = cast(list[list[ScoredRun]], scored)
    return [item for repeat in repeats for item in repeat]


def cost_profile(scored: list[ScoredRun] | list[list[ScoredRun]]) -> dict[str, float]:
    """Where a harness spends, per task: model calls, tool calls and tokens.

    Read from the recorded spans, so it works for cached runs. Token counts exist only
    for model-backed adapters, whose model replies carry ``usage``.
    """
    totals = {"model_calls": 0.0, "tool_calls": 0.0, "input_tokens": 0.0, "output_tokens": 0.0}
    observations = _all_scored(scored)
    for item in observations:
        for span in load_spans(item.run.run_id):
            if span.operation == "model.call":
                totals["model_calls"] += 1
                usage = span.output.get("usage", {}) if isinstance(span.output, dict) else {}
                totals["input_tokens"] += usage.get("input_tokens", 0)
                totals["output_tokens"] += usage.get("output_tokens", 0)
            elif span.operation == "tool.call":
                totals["tool_calls"] += 1
    n = max(1, len(observations))
    profile = {f"mean_{key}_per_task": round(value / n, 1) for key, value in totals.items()}
    profile["mean_cost_usd_per_task"] = round(sum(s.run.cost_units for s in observations) / n, 7)
    profile["p95_latency_ms_per_task"] = round(
        percentile([s.run.latency_ms for s in observations], 0.95), 1
    )
    return profile


@dataclass
class RoundResult:
    round_id: str
    directory: Path
    champion: Harness
    evidence: EvidencePack
    candidates: list[Candidate]
    decision: SelectionDecision
    selection_reports: dict[str, PairedReport] = field(default_factory=dict)
    winner: Harness | None = None
    attempts: list[Attempt] = field(default_factory=list)
    dev_reports: dict[str, PairedReport] = field(default_factory=dict)


def _search_settings(
    screening: Screening, gate: GatePolicy, compose: bool, probe_dev: bool, tie_pairs: int = 0
) -> dict[str, Any]:
    goal = gate.selection.objective
    if screening.strategy in ("staged", "predicted", "adaptive") and goal != "quality":
        raise ValueError(
            "This screen ranks only success. Use full, random or hybrid for this goal."
        )
    settings = asdict(replace(screening, objective=goal))
    if type(tie_pairs) is not int:
        raise ValueError("Tie probes require a nonnegative integer")
    if tie_pairs:
        if screening.strategy != "adaptive" or tie_pairs < 0:
            raise ValueError("Tie probes require adaptive screening and a nonnegative allowance")
        settings["tie_pairs"] = tie_pairs
    if compose:
        settings["composition"] = "pairwise-dev-v1"
    if probe_dev:
        settings["probe_dev"] = True
    return settings


def run_round(
    champion: Harness,
    dev: Dataset,
    selection: Dataset,
    proposer: Proposer,
    gate: GatePolicy,
    *,
    count: int = 5,
    screening: Screening = FULL,
    tie_pairs: int = 0,
    compose: bool = False,
    probe_dev: bool = False,
    budget_usd: float | None = None,
    history: list[Attempt] | None = None,
    recipe: ResolvedRecipe | None = None,
    selected_parent: ParentDecision | None = None,
    global_incumbent: Harness | None = None,
    lessons: list[MemoryLesson] | None = None,
    screening_seed_offset: int = 0,
    notebook: str = "",
) -> RoundResult:
    history = history or []
    if dev.split != "dev" or selection.split != "selection":
        raise ValueError("run_round needs the dev and selection splits")
    adapter = get_adapter(champion.manifest.adapter)
    if count < 1:
        raise ValueError("Candidate count must be positive")
    if probe_dev and not adapter.deterministic:
        raise ValueError("DEV probes require a deterministic adapter")
    if screening.strategy in ("staged", "hybrid", "adaptive") and not adapter.deterministic:
        raise ValueError("Staged screening requires a deterministic adapter")
    search_settings = _search_settings(screening, gate, compose, probe_dev, tie_pairs)
    recipe_data = (
        recipe.checked_settings(champion.manifest.adapter, proposer, screening, budget_usd)
        if recipe is not None
        else None
    )
    operators = recipe.recipe.operators if recipe is not None else OperatorPlan()
    selection_baseline = global_incumbent if global_incumbent is not None else champion
    if global_incumbent is None:
        # ``evolve`` resolves the selector once with its complete parent history.
        # Direct callers retain the bounded incumbent-only default.
        parent = selected_parent or select_parent(operators, champion)
        if parent.parent is not None and parent.parent is not champion:
            raise ValueError("Parent selector cannot choose a non-incumbent harness")
        if parent.parent is None:
            raise ValueError(f"Parent selector abstained: {parent.reason}")
        champion = parent.parent
    scope = ExperienceScope.from_run(
        champion,
        dev,
        selection,
        gate,
        search_settings,
        count,
        proposer_name=proposer.name,
        recipe=recipe_data,
    )
    config = {
        "experience_key": scope.key,
        "version": 1,
        "champion_sha": champion.sha,
        "dev": dev.describe(),
        "selection": selection.describe(),
        "proposer": proposer.name,
        "count": count,
        "gate": gate.model_dump(),
        "history_sha": sha256_text(canonical_json([a.model_dump() for a in history])),
        "screening": search_settings,
        "budget_usd": budget_usd,
        "repeats": adapter.repeats,
    }
    if selection_baseline.sha != champion.sha:
        config["selection_baseline_sha"] = selection_baseline.sha
    if recipe_data is not None:
        config["recipe"] = recipe_data
    digest = sha256_text(canonical_json(config))
    round_id = short_id("rnd", digest, uuid4().hex)
    directory = artifact_root() / "rounds" / round_id
    directory.mkdir(parents=True, exist_ok=False)
    write_json(
        directory / "config.json",
        {"config_sha": digest, "config": config, "experience_scope": scope.describe()},
    )
    active = active_ledger()
    if active and budget_usd is not None and active.cap_usd != budget_usd:
        raise ValueError("Nested round cannot change the active USD cap")
    with nullcontext(active) if active else ledger_scope(budget_usd, directory):
        try:
            result = _evaluate_round(
                champion,
                dev,
                selection,
                proposer,
                gate,
                count,
                replace(screening, objective=gate.selection.objective),
                compose,
                probe_dev,
                history,
                directory,
                operators,
                tie_pairs,
                selection_baseline=selection_baseline,
                lessons=list(lessons or []),
                screening_seed_offset=screening_seed_offset,
                notebook=notebook,
            )
            record_experience(scope, round_id, result.attempts)
            return result
        except SpendLimitReached as exc:
            write_json(directory / "incomplete.json", {"reason": str(exc), "round_id": round_id})
            raise


def _evaluate_round(
    champion: Harness,
    dev: Dataset,
    selection: Dataset,
    proposer: Proposer,
    gate: GatePolicy,
    count: int,
    screening: Screening,
    compose: bool,
    probe_dev: bool,
    history: list[Attempt],
    directory: Path,
    operators: OperatorPlan,
    tie_pairs: int,
    *,
    selection_baseline: Harness | None = None,
    lessons: list[MemoryLesson] | None = None,
    screening_seed_offset: int = 0,
    notebook: str = "",
) -> RoundResult:
    baseline_for_selection = selection_baseline if selection_baseline is not None else champion
    round_id = directory.name
    adapter = get_adapter(champion.manifest.adapter)
    snapshot_harness(champion)
    if baseline_for_selection.sha != champion.sha:
        snapshot_harness(baseline_for_selection)

    dev_champion = evaluate_repeats(champion, dev)
    failures, evidence = analyze_repeats(champion, dev, dev_champion, adapter)
    goal = gate.selection.objective
    preflight = dev_preflight(_all_scored(dev_champion), goal)
    blocked = preflight["blocked"]
    write_json(directory / "preflight.json", preflight)
    # The limits a candidate must meet are policy, not secrets: show them.
    evidence = evidence.model_copy(
        update={
            "constraints": {
                **evidence.constraints,
                "gate": gate.selection.model_dump(),
                "dev_headroom": preflight,
                "champion_cost_profile_dev": cost_profile(dev_champion),
                "cost_unit": "simulated fixture units" if adapter.deterministic else "USD",
            }
        }
    )
    write_json(directory / "evidence.json", evidence.model_dump())
    write_json(directory / "failures.json", [f.model_dump() for f in failures])
    write_json(directory / "repeat_evidence.json", repeat_evidence_archive(dev_champion, failures))

    proposer_evidence = evidence
    if screening.strategy == "minibatch" and len(dev.tasks) >= 2:
        mb_sample = minibatch_sample(dev_champion[0], screening, seed_offset=screening_seed_offset)
        mb_task_ids = {row.task.id for row in mb_sample}
        mb_failures = [f for f in failures if f.task_id in mb_task_ids]
        if mb_failures:
            mb_clusters = _clusters(
                champion, mb_failures, adapter, len(mb_sample) * len(dev_champion)
            )
            mb_failed_count = sum(not row.score.success for row in mb_sample)
            proposer_evidence = evidence.model_copy(
                update={
                    "clusters": mb_clusters,
                    "constraints": {
                        **evidence.constraints,
                        "minibatch_focus": {
                            "task_ids": [row.task.id for row in mb_sample],
                            "failed_tasks": mb_failed_count,
                            "control_tasks": len(mb_sample) - mb_failed_count,
                            "note": (
                                "Proposals are screened first on this exact DEV minibatch "
                                "before full DEV verification."
                            ),
                        },
                    },
                }
            )

    if notebook.strip():
        (directory / "notebook.md").write_text(notebook, encoding="utf-8")

    context = ProposerContext(
        evidence=proposer_evidence,
        manifest=champion.manifest,
        base_harness_sha=champion.sha,
        mutable_files={rel: champion.files[rel] for rel in champion.manifest.allowed_mutations},
        history=history,
        lessons=list(lessons or []),
        notebook=notebook,
    )
    raw = proposer.propose(context, count) if not blocked else []
    if compose:
        raw = compose_proposals(context, raw, count, plan=CompositionPlan("pairwise-dev-v1"))
    proposals = rank_proposals(operators, raw)
    write_json(
        directory / "critic.json", review_dev_playbook(operators, proposer_evidence, proposals)
    )
    selection_champion = None

    candidates: list[Candidate] = []
    verdicts: list[CandidateVerdict] = []
    reports: dict[str, PairedReport] = {}
    dev_results: dict[str, tuple[PairedReport, list[list[ScoredRun]]]] = {}
    for proposal in proposals:
        write_json(directory / "proposals" / f"{proposal.proposal_id}.json", proposal.model_dump())
        candidate = materialize(champion, proposal)
        candidates.append(candidate)
        (directory / "proposals" / f"{proposal.proposal_id}.diff").write_text(candidate.diff)
    kept, audit = screen(
        screening,
        candidates,
        dev,
        dev_champion[0],
        extra_pairs=tie_pairs,
        seed_offset=screening_seed_offset,
    )
    write_json(directory / "screening.json", audit)
    for candidate in candidates:
        proposal = candidate.proposal
        predicted = proposal.predicted_effect.expected_delta_pp
        if not candidate.ok or candidate.harness is None:
            verdicts.append(
                CandidateVerdict(
                    proposal_id=proposal.proposal_id,
                    candidate_sha=None,
                    stage="static_gate",
                    eligible=False,
                    reasons=candidate.errors,
                    predicted_delta_pp=predicted,
                )
            )
            continue
        sha = candidate.harness.sha
        registry.record(sha, "VALIDATED", proposal_id=proposal.proposal_id, parent_sha=champion.sha)

        if proposal.proposal_id not in kept:
            verdicts.append(
                CandidateVerdict(
                    proposal_id=proposal.proposal_id,
                    candidate_sha=sha,
                    stage="screened_out",
                    eligible=False,
                    reasons=[f"{screening.strategy} screening skipped full DEV"],
                    predicted_delta_pp=predicted,
                )
            )
            continue
        dev_candidate = evaluate_repeats(candidate.harness, dev)
        dev_report = build_report(
            dev_champion, dev_candidate, dev, deterministic=adapter.deterministic
        )
        report_io.save(dev_report)
        dev_results[proposal.proposal_id] = (dev_report, dev_candidate)
        smoke = dev_gaps(dev_report, gate.selection)
        # A regression already visible on DEV must not be waved through to SELECTION.
        smoke.extend(
            f"on DEV: {reason}" for reason in constraint_violations(dev_report, gate.selection)
        )
        if smoke:
            registry.record(sha, "REJECTED", stage="dev_smoke", reasons=smoke)
            verdicts.append(
                CandidateVerdict(
                    proposal_id=proposal.proposal_id,
                    candidate_sha=sha,
                    stage="dev_smoke",
                    eligible=False,
                    reasons=smoke,
                    dev_delta_pp=dev_report.delta_pp,
                    predicted_delta_pp=predicted,
                )
            )
            continue

        if probe_dev:
            verdicts.append(
                CandidateVerdict(
                    proposal_id=proposal.proposal_id,
                    candidate_sha=sha,
                    stage="dev_probe",
                    eligible=False,
                    reasons=[],
                    dev_delta_pp=dev_report.delta_pp,
                    predicted_delta_pp=predicted,
                    experiment_id=dev_report.experiment_id,
                )
            )
            continue
        registry.record(sha, "CANDIDATE", proposal_id=proposal.proposal_id)
        if selection_champion is None:
            selection_champion = evaluate_repeats(baseline_for_selection, selection)
        sel_report = build_report(
            selection_champion,
            evaluate_repeats(candidate.harness, selection),
            selection,
            deterministic=adapter.deterministic,
        )
        report_io.save(sel_report)
        reports[proposal.proposal_id] = sel_report
        violations = constraint_violations(sel_report, gate.selection)
        gaps = [] if violations else evidence_gaps(sel_report, gate.selection)
        reasons = violations + gaps
        verdicts.append(
            CandidateVerdict(
                proposal_id=proposal.proposal_id,
                candidate_sha=sha,
                stage="eligible" if not reasons else "selection",
                eligible=not reasons,
                reasons=reasons,
                dev_delta_pp=dev_report.delta_pp,
                selection_delta_pp=sel_report.delta_pp,
                selection_ci95_pp=sel_report.ci95_pp,
                cost_multiplier=sel_report.cost_multiplier,
                predicted_delta_pp=predicted,
                experiment_id=sel_report.experiment_id,
            )
        )
        if reasons:
            registry.record(sha, "REJECTED", stage="selection", reasons=reasons)

    measured = {
        pid: {
            "experiment_id": report.experiment_id,
            "gain": dev_gain(report, gate.selection),
            "constraints": constraint_violations(report, gate.selection),
            "advances": not dev_gaps(report, gate.selection)
            and not constraint_violations(report, gate.selection),
        }
        for pid, (report, _) in dev_results.items()
    }
    advances = sum(row["advances"] is True for row in measured.values())
    write_json(
        directory / "reachability.json",
        {
            "objective": goal,
            "probe_dev": probe_dev,
            "blocked": blocked,
            "proposed": len(candidates),
            "legal": sum(c.ok for c in candidates),
            "measured": measured,
            "advances": advances,
        },
    )
    decision = decide(
        round_id,
        baseline_for_selection.sha,
        verdicts,
        {c.proposal.proposal_id: c.changed_lines for c in candidates},
        gate=gate.selection,
        reports=reports,
    )
    if blocked or probe_dev or not advances:
        rationale = (
            f"DEV baseline for {goal}: {blocked}. No proposal requested."
            if blocked
            else f"{advances}/{len(measured)} DEV proposals improved {goal} within constraints. "
            "SELECTION was not run."
        )
        decision = decision.model_copy(update={"rationale": rationale})
    winner = next(
        (c.harness for c in candidates if c.proposal.proposal_id == decision.winner_proposal_id),
        None,
    )
    if winner is not None:
        registry.record(
            winner.sha,
            "SELECTED",
            objective=goal,
            dataset_id=selection.dataset_id,
            round_id=round_id,
            proposal_id=decision.winner_proposal_id,
            parent_sha=champion.sha,
        )
    write_json(directory / "decision.json", decision.model_dump())

    by_id = {v.proposal_id: v for v in verdicts}
    mb_stage = (
        audit["stages"][0] if screening.strategy == "minibatch" and audit.get("stages") else None
    )
    attempts: list[Attempt] = []
    for candidate in candidates:
        proposal = candidate.proposal
        verdict = by_id[proposal.proposal_id]
        if verdict.stage == "screened_out":
            if mb_stage is None:
                continue
            net_wins = mb_stage.get("net_wins", {}).get(proposal.proposal_id)
            mb_size = mb_stage.get("minibatch_size", len(mb_stage.get("task_ids", [])))
            attempts.append(
                Attempt(
                    proposal_id=proposal.proposal_id,
                    base_harness_sha=champion.sha,
                    mechanism=proposal.mechanism,
                    hypothesis=proposal.hypothesis,
                    diff=candidate.diff,
                    predicted_delta_pp=proposal.predicted_effect.expected_delta_pp,
                    outcome=(
                        f"screened out on {mb_size}-task DEV minibatch "
                        f"(net_wins={int(net_wins):+d})"
                        if net_wins is not None
                        else "screened out on DEV minibatch"
                    ),
                )
            )
            continue
        attempt = Attempt(
            proposal_id=proposal.proposal_id,
            base_harness_sha=champion.sha,
            mechanism=proposal.mechanism,
            hypothesis=proposal.hypothesis,
            diff=candidate.diff,
            predicted_delta_pp=proposal.predicted_effect.expected_delta_pp,
            outcome=(
                "passed DEV"
                if verdict.stage in ("selection", "eligible", "dev_probe")
                else f"rejected at {verdict.stage}: {'; '.join(verdict.reasons)}"
            ),
        )
        if proposal.proposal_id in dev_results:
            dev_report, dev_candidate = dev_results[proposal.proposal_id]
            champion_successes: dict[str, list[ScoredRun]] = {}
            champion_counts: dict[str, int] = {}
            for repeat in dev_champion:
                for item in repeat:
                    champion_counts[item.task.id] = champion_counts.get(item.task.id, 0) + 1
                    if item.score.success:
                        champion_successes.setdefault(item.task.id, []).append(item)
            candidate_successes: dict[str, int] = {}
            candidate_counts: dict[str, int] = {}
            for repeat in dev_candidate:
                for item in repeat:
                    candidate_counts[item.task.id] = candidate_counts.get(item.task.id, 0) + 1
                    candidate_successes[item.task.id] = candidate_successes.get(
                        item.task.id, 0
                    ) + int(item.score.success)
            regressed_tasks = {
                task_id
                for task_id, successful_runs in champion_successes.items()
                if candidate_counts.get(task_id, 0)
                and len(successful_runs) / champion_counts[task_id]
                > candidate_successes.get(task_id, 0) / candidate_counts[task_id]
            }
            regressed = [
                item
                for repeat in dev_candidate
                for item in repeat
                if not item.score.success and item.task.id in regressed_tasks
            ]
            examples: list[dict[str, Any]] = []
            seen_families: set[str] = set()
            diagnosed: list[tuple[ScoredRun, list[ScoredRun], Any]] = []
            for item in regressed:
                failure = adapter.diagnose(item, load_spans(item.run.run_id), dev.fixture_dir)
                if failure is not None:
                    if (
                        failure.run_id != item.run.run_id
                        or failure.trace_id != item.run.trace_id
                        or failure.task_id != item.task.id
                        or failure.family_id != item.task.family_id
                    ):
                        raise ValueError("candidate regression diagnosis does not match its run")
                    diagnosed.append((item, champion_successes[item.task.id], failure))
            for item, successful_runs, failure in sorted(
                diagnosed,
                key=lambda value: (value[2].category, value[0].task.id, value[0].run.trace_id),
            ):
                if item.task.family_id in seen_families or len(examples) >= MAX_REGRESSION_EXAMPLES:
                    continue
                seen_families.add(item.task.family_id)
                ordered_successes = sorted(successful_runs, key=lambda run: run.run.trace_id)
                examples.append(
                    {
                        "failure": failure.category,
                        **failure.evidence,
                        "matched_success_trace_ids": [
                            run.run.trace_id for run in ordered_successes
                        ],
                        "champion_behaviour": (
                            ordered_successes[0].run.output.metadata
                            if ordered_successes[0].run.output
                            else None
                        ),
                    }
                )
            attempt = attempt.model_copy(
                update={
                    "dev_delta_pp": dev_report.delta_pp,
                    "dev_objective_gain": dev_gain(dev_report, gate.selection),
                    "dev_violations": constraint_violations(dev_report, gate.selection),
                    "dev_cost_multiplier": dev_report.cost_multiplier,
                    "dev_cost_profile": cost_profile(dev_candidate),
                    "dev_delta_by_category_pp": {
                        name: c.delta_pp for name, c in dev_report.per_category.items()
                    },
                    "dev_regressions": examples,
                }
            )
        attempts.append(attempt)
    write_json(directory / "attempts.json", [a.model_dump() for a in attempts])
    result = RoundResult(
        round_id=round_id,
        directory=directory,
        champion=champion,
        evidence=evidence,
        candidates=candidates,
        decision=decision,
        selection_reports=reports,
        dev_reports={pid: report for pid, (report, _) in dev_results.items()},
        attempts=attempts,
        winner=winner,
    )
    (directory / "report.md").write_text(round_markdown(result))
    return result


def round_markdown(result: RoundResult) -> str:
    evidence, decision = result.evidence, result.decision
    metrics = evidence.baseline_metrics
    lines = [
        f"# Evolution round `{result.round_id}`",
        "",
        f"Objective **{decision.objective}**",
        "",
        f"Champion `{result.champion.short_sha}` on DEV: success {metrics['success']:.3f}, "
        f"Recall@5 {metrics['recall_at_5']:.3f} over {int(metrics['n_tasks'])} tasks.",
        "",
        "## Failure clusters (DEV)",
        "",
        "| Cluster | Category | Count | Severity | Linked artifacts | Example traces |",
        "|---|---|---:|---|---|---|",
    ]
    for c in evidence.clusters:
        lines.append(
            f"| `{c.cluster_id}` | {c.category} | {c.count}/{c.sample_size} | {c.severity} "
            f"| {', '.join(c.linked_artifacts) or '-'} | {', '.join(c.trace_ids[:3])} |"
        )
    lines += ["", "## Proposals", ""]
    by_id = {v.proposal_id: v for v in decision.verdicts}
    for candidate in result.candidates:
        p = candidate.proposal
        v = by_id[p.proposal_id]
        outcome = "ELIGIBLE" if v.eligible else "rejected at " + v.stage
        if v.stage == "dev_probe":
            outcome = "advanced on DEV only"
        if v.stage == "screened_out":
            outcome = "screened out"
        lines += [
            f"### `{p.proposal_id}` — {p.mechanism}",
            "",
            f"- **Hypothesis:** {p.hypothesis}",
            f"- **Prediction (before testing):** {p.predicted_effect.expected_delta_pp:+.1f} pp "
            f"success by fixing `{p.predicted_effect.target_failure}`; possible regressions: "
            f"{'; '.join(p.predicted_effect.possible_regressions) or 'none stated'}",
            f"- **Evidence traces:** {', '.join(p.evidence_trace_ids[:5])}",
            f"- **Edited files:** {', '.join(p.edits)} ({candidate.changed_lines} changed lines)",
            f"- **Outcome:** {outcome}" + (f" — {'; '.join(v.reasons)}" if v.reasons else ""),
            "",
        ]
    lines += [
        "## Tournament",
        "",
        "| Proposal | Mechanism | Predicted | DEV | SELECTION | 95% CI | Cost | Verdict |",
        "|---|---|---:|---:|---:|---|---:|---|",
    ]
    mechanism = {c.proposal.proposal_id: c.proposal.mechanism for c in result.candidates}

    def pp(value: float | None) -> str:
        return "-" if value is None else f"{value:+.1f} pp"

    for v in decision.verdicts:
        ci = (
            "-"
            if v.selection_ci95_pp is None
            else (f"[{v.selection_ci95_pp[0]:+.1f}, {v.selection_ci95_pp[1]:+.1f}]")
        )
        cost = "-" if v.cost_multiplier is None else f"{v.cost_multiplier:.2f}x"
        verdict = (
            "DEV probe"
            if v.stage == "dev_probe"
            else "screened out"
            if v.stage == "screened_out"
            else "eligible"
            if v.eligible
            else f"rejected ({v.stage})"
        )
        lines.append(
            f"| `{v.proposal_id}` | {mechanism[v.proposal_id]} | {pp(v.predicted_delta_pp)} "
            f"| {pp(v.dev_delta_pp)} | {pp(v.selection_delta_pp)} | {ci} | {cost} | {verdict} |"
        )
    if result.dev_reports:
        lines += ["", "## Objective on DEV", ""]
        for pid, report in result.dev_reports.items():
            lines.append(f"- `{pid}` {describe_gain(report, decision.objective)}")
    if result.selection_reports:
        lines += ["", "## Objective on SELECTION", ""]
        for pid, report in result.selection_reports.items():
            lines.append(f"- `{pid}` {describe_gain(report, decision.objective)}")
    lines += ["", f"## Decision: **{decision.decision}**", "", decision.rationale, ""]
    return "\n".join(lines)


@dataclass
class EvolutionResult:
    evolution_id: str
    directory: Path
    start: Harness
    final: Harness
    rounds: list[RoundResult]
    cumulative: PairedReport | None
    incomplete_reason: str | None = None


def evolve(
    champion: Harness,
    dev: Dataset,
    selection: Dataset,
    proposer: Proposer,
    gate: GatePolicy,
    *,
    max_rounds: int = 4,
    count: int = 5,
    screening: Screening = FULL,
    tie_pairs: int = 0,
    compose: bool = False,
    probe_dev: bool = False,
    budget_usd: float | None = None,
    patience: int = 2,
    min_progress_pp: float | None = None,
    resume: bool = False,
    history: list[Attempt] | None = None,
    should_stop: Callable[[], str | None] | None = None,
    recipe: ResolvedRecipe | None = None,
    lineage_memory: bool = False,
    archive_size: int | None = None,
    notebook: ResearchNotebook | None = None,
) -> EvolutionResult:
    start = champion
    rounds: list[RoundResult] = []
    history = list(history or [])
    progress = None
    if min_progress_pp is not None:
        if gate.selection.objective != "quality":
            raise ValueError("Minimum DEV progress applies only to quality")
        progress = ProgressWindow(patience, min_progress_pp)
    if max_rounds < 1 or patience < 1:
        raise ValueError("Rounds and patience must be positive")
    search_settings = _search_settings(screening, gate, compose, probe_dev, tie_pairs)
    recipe_data = (
        recipe.checked_settings(champion.manifest.adapter, proposer, screening, budget_usd)
        if recipe is not None
        else None
    )
    operators = recipe.recipe.operators if recipe is not None else OperatorPlan()
    stalled = 0
    reason = None
    parent_history: list[Harness] = [champion]
    archive = ParentArchive(max_size=archive_size) if archive_size is not None else None
    if archive is not None:
        archive.record(
            champion,
            dev_score=0.0,
            parent_sha=None,
            round_added=0,
            global_incumbent_sha=champion.sha,
        )
    evolution_id = short_id("evo", uuid4().hex)
    directory = artifact_root() / "evolution" / evolution_id
    directory.mkdir(parents=True, exist_ok=False)
    scope = ExperienceScope.from_run(
        champion,
        dev,
        selection,
        gate,
        search_settings,
        count,
        proposer_name=proposer.name,
        recipe=recipe_data,
    )
    if resume:
        imported = import_compatible_rounds(scope)
        loaded = load_experience(scope, champion.sha, gate)
        loaded.audit["round_import"] = imported
        write_json(directory / "resume.json", loaded.audit)
        history = loaded.attempts + history
    incomplete = None
    cumulative = None
    lineage_audits: list[dict[str, Any]] = []
    current_notebook = ""
    try:
        with ledger_scope(budget_usd, directory):
            for round_idx in range(max_rounds):
                if archive is not None:
                    pick = archive.select_next_parent(champion, allow_revisit=True)
                    round_parent = pick.parent
                    global_incumbent_for_round: Harness | None = (
                        champion if pick.requires_global_baseline_gate else None
                    )
                    parent_decision = ParentDecision(round_parent, pick.reason)
                else:
                    parent_decision = select_parent(operators, champion, tuple(parent_history))
                    if parent_decision.parent is None:
                        reason = f"parent_abstained:{parent_decision.reason}"
                        break
                    round_parent = parent_decision.parent
                    global_incumbent_for_round = None

                round_lessons: list[MemoryLesson] = []
                if lineage_memory:
                    lineage_shas = (
                        archive.lineage_for(round_parent.sha)
                        if archive is not None
                        else tuple(reversed([h.sha for h in parent_history]))
                    )
                    loaded_lineage = load_lineage_experience(scope, lineage_shas, gate)
                    round_lessons = loaded_lineage.lessons
                    lineage_audits.append(loaded_lineage.audit)

                result = run_round(
                    round_parent,
                    dev,
                    selection,
                    proposer,
                    gate,
                    count=count,
                    history=history,
                    screening=screening,
                    tie_pairs=tie_pairs,
                    compose=compose,
                    probe_dev=probe_dev,
                    budget_usd=budget_usd,
                    recipe=recipe,
                    selected_parent=parent_decision,
                    global_incumbent=global_incumbent_for_round,
                    lessons=round_lessons if lineage_memory else None,
                    screening_seed_offset=round_idx,
                    notebook=current_notebook,
                )
                rounds.append(result)
                if notebook is not None:
                    current_notebook = notebook.update(
                        current_notebook,
                        result.evidence,
                        result.attempts,
                        round_index=round_idx + 1,
                        promoted=result.winner is not None,
                    )
                    (directory / "notebook.md").write_text(current_notebook, encoding="utf-8")
                if archive is not None:
                    parent_dev_rate = float(result.evidence.baseline_metrics.get("success", 0.0))
                    archive.record(
                        round_parent,
                        dev_score=parent_dev_rate,
                        global_incumbent_sha=champion.sha,
                    )
                    best_dev_delta = max(
                        (r.delta_pp for r in result.dev_reports.values()), default=0.0
                    )
                    archive.record_branch_outcome(
                        round_parent.sha,
                        promoted=result.winner is not None,
                        best_child_delta_pp=best_dev_delta,
                    )
                if probe_dev:
                    reason = "dev_probe"
                    break
                if (
                    result.evidence.constraints["dev_headroom"]["blocked"]
                    and round_parent.sha == champion.sha
                ):
                    reason = "no_dev_headroom"
                    break
                history = history + result.attempts
                if result.winner is not None:
                    champion, stalled = result.winner, 0
                    parent_history.append(champion)
                    if archive is not None:
                        winner_id = result.decision.winner_proposal_id
                        winner_dev_rate = (
                            float(result.dev_reports[winner_id].success_candidate)
                            if winner_id and winner_id in result.dev_reports
                            else float(result.evidence.baseline_metrics.get("success", 0.0))
                        )
                        archive.record(
                            champion,
                            dev_score=winner_dev_rate,
                            parent_sha=round_parent.sha,
                            round_added=round_idx + 1,
                            global_incumbent_sha=champion.sha,
                        )
                reason = should_stop() if should_stop else None
                if reason is None:
                    reason = operator_stop_reason(operators, len(rounds))
                if reason:
                    print(f"stopping after round {len(rounds)}: {reason}", file=sys.stderr)
                    break
                if progress is not None:
                    winner_id = result.decision.winner_proposal_id
                    gain = result.dev_reports[winner_id].delta_pp if winner_id else 0.0
                    if progress.observe(gain):
                        reason = "low_dev_progress"
                        break
                if result.winner is not None:
                    continue
                stalled += 1
                # A proposer that learns from its rejected attempts (or an active archive
                # that can revisit another parent) gets `patience` rounds without a winner.
                can_continue = proposer.learns_from_history or (
                    archive is not None and len(archive) > 1
                )
                if not can_continue or stalled >= patience:
                    reason = "no_change" if not can_continue else "patience"
                    break
            if lineage_memory:
                write_json(directory / "lineage_audit.json", lineage_audits)
            if archive is not None:
                write_json(directory / "archive.json", archive.describe())
            if champion.sha != start.sha:
                cumulative = build_report(
                    evaluate_repeats(start, selection),
                    evaluate_repeats(champion, selection),
                    selection,
                    deterministic=get_adapter(start.manifest.adapter).deterministic,
                )
                report_io.save(cumulative)
    except SpendLimitReached as exc:
        reason = "budget_incomplete"
        incomplete = str(exc)
    settings = {
        "first_round_config_sha": read_json(rounds[0].directory / "config.json")["config_sha"]
        if rounds
        else None,
        "max_rounds": max_rounds,
        "patience": patience,
        "start": start.sha,
        "proposer": proposer.name,
        "count": count,
        "screening": search_settings,
        "budget_usd": budget_usd,
        "gate": gate.model_dump(),
        "dev": dev.describe(),
        "selection": selection.describe(),
    }
    if progress is not None:
        settings["min_progress_pp"] = progress.minimum_pp
        write_json(directory / "progress.json", {"dev_gains_pp": progress.gains})
    if recipe_data is not None:
        settings["recipe"] = recipe_data
    config_sha = sha256_text(canonical_json(settings))
    outcome = EvolutionResult(
        evolution_id, directory, start, champion, rounds, cumulative, incomplete
    )
    write_json(
        directory / "summary.json",
        {
            "evolution_id": evolution_id,
            "config_sha": config_sha,
            "settings": settings,
            "screening": search_settings,
            "stop_reason": reason or "max_rounds",
            "incomplete_reason": incomplete,
            "start_sha": start.sha,
            "final_sha": champion.sha,
            "proposer": proposer.name,
            "rounds": [
                {
                    "round_id": r.round_id,
                    "champion_sha": r.champion.sha,
                    "decision": r.decision.decision,
                    "winner_proposal_id": r.decision.winner_proposal_id,
                    "winner_sha": r.decision.winner_sha,
                }
                for r in rounds
            ],
            "cumulative_experiment_id": cumulative.experiment_id if cumulative else None,
        },
    )
    (directory / "report.md").write_text(evolution_markdown(outcome, recipe))
    return outcome


def evolution_markdown(outcome: EvolutionResult, recipe: ResolvedRecipe | None = None) -> str:
    lines = [
        f"# Evolution run `{outcome.evolution_id}`",
        "",
        f"Start `{outcome.start.short_sha}` -> final `{outcome.final.short_sha}` "
        f"in {len(outcome.rounds)} round(s).",
    ]
    if outcome.rounds:
        lines += ["", f"Objective **{outcome.rounds[0].decision.objective}**"]
    if recipe is not None:
        lines += ["", f"Recipe: `{recipe.recipe.identifier}` ({recipe.proposer_name})."]
    lines += [
        "",
        "| Round | Champion | Decision | Winner | Mechanism | SELECTION delta |",
        "|---:|---|---|---|---|---:|",
    ]
    for n, r in enumerate(outcome.rounds, 1):
        d = r.decision
        winner = next((v for v in d.verdicts if v.proposal_id == d.winner_proposal_id), None)
        mechanism = next(
            (
                c.proposal.mechanism
                for c in r.candidates
                if c.proposal.proposal_id == d.winner_proposal_id
            ),
            "-",
        )
        delta = f"{winner.selection_delta_pp:+.1f} pp" if winner else "-"
        lines.append(
            f"| {n} | `{r.champion.short_sha}` | {d.decision} | "
            f"`{(d.winner_sha or '-')[:12]}` | {mechanism} | {delta} |"
        )
    if outcome.incomplete_reason:
        lines += ["", f"INCOMPLETE: {outcome.incomplete_reason}. Only completed rounds count."]
    if outcome.cumulative:
        c = outcome.cumulative
        lines += ["", describe_gain(c, outcome.rounds[0].decision.objective)]
        lines += [
            "",
            f"Cumulative on SELECTION: {c.success_baseline:.3f} -> {c.success_candidate:.3f} "
            f"({c.delta_pp:+.2f} pp, 95% CI [{c.ci95_pp[0]:+.2f}, {c.ci95_pp[1]:+.2f}] pp).",
            "",
            "> SELECTION was reused in every round, so this number is optimistically biased. "
            "Only the sealed holdout check is an unbiased estimate.",
        ]
    elif outcome.final.sha == outcome.start.sha:
        lines += ["", "No candidate was selected. The champion is unchanged."]
    return "\n".join(lines) + "\n"
