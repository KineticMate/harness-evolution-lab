"""One evolution round and the multi-round loop.

Funnel: evidence (DEV) -> proposals -> static/security gate -> DEV smoke ->
paired SELECTION -> constraints -> evidence of improvement -> WINNER | NO_CHANGE.
The proposer never receives anything derived from SELECTION or SEALED.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from hel.control.policy import GatePolicy
from hel.core.adapter import get_adapter
from hel.core.harness import Harness, snapshot_harness
from hel.core.types import CandidateVerdict, EvidencePack, PairedReport, SelectionDecision
from hel.core.util import artifact_root, short_id, write_json
from hel.evaluation import report as report_io
from hel.evaluation.compare import build_report
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import evaluate
from hel.evolution import registry
from hel.evolution.evidence import analyze
from hel.evolution.patcher import Candidate, materialize
from hel.evolution.proposer import Proposer, ProposerContext
from hel.evolution.selection import constraint_violations, decide, evidence_gaps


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


def run_round(
    champion: Harness,
    dev: Dataset,
    selection: Dataset,
    proposer: Proposer,
    gate: GatePolicy,
    *,
    count: int = 5,
) -> RoundResult:
    if dev.split != "dev" or selection.split != "selection":
        raise ValueError("run_round needs the dev and selection splits")
    adapter = get_adapter(champion.manifest.adapter)
    round_id = short_id("rnd", champion.sha, dev.checksum, selection.checksum, proposer.name)
    directory = artifact_root() / "rounds" / round_id
    snapshot_harness(champion)

    dev_champion = evaluate(champion, dev)
    failures, evidence = analyze(champion, dev, dev_champion, adapter)
    write_json(directory / "evidence.json", evidence.model_dump())
    write_json(directory / "failures.json", [f.model_dump() for f in failures])

    context = ProposerContext(
        evidence=evidence,
        manifest=champion.manifest,
        base_harness_sha=champion.sha,
        mutable_files={rel: champion.files[rel] for rel in champion.manifest.allowed_mutations},
    )
    proposals = proposer.propose(context, count)
    selection_champion = evaluate(champion, selection)

    candidates: list[Candidate] = []
    verdicts: list[CandidateVerdict] = []
    reports: dict[str, PairedReport] = {}
    for proposal in proposals:
        write_json(directory / "proposals" / f"{proposal.proposal_id}.json", proposal.model_dump())
        candidate = materialize(champion, proposal)
        candidates.append(candidate)
        (directory / "proposals" / f"{proposal.proposal_id}.diff").write_text(candidate.diff)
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

        dev_report = build_report(dev_champion, evaluate(candidate.harness, dev), dev)
        report_io.save(dev_report)
        smoke: list[str] = []
        if dev_report.hard_failures:
            smoke.append(f"{dev_report.hard_failures} DEV runs ended in error or over budget")
        if dev_report.delta_pp <= 0:
            smoke.append(f"no improvement on DEV ({dev_report.delta_pp:+.2f} pp)")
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

        registry.record(sha, "CANDIDATE", proposal_id=proposal.proposal_id)
        sel_report = build_report(
            selection_champion, evaluate(candidate.harness, selection), selection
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

    decision = decide(
        round_id,
        champion.sha,
        verdicts,
        {c.proposal.proposal_id: c.changed_lines for c in candidates},
    )
    winner = next(
        (c.harness for c in candidates if c.proposal.proposal_id == decision.winner_proposal_id),
        None,
    )
    if winner is not None:
        registry.record(
            winner.sha,
            "SELECTED",
            round_id=round_id,
            proposal_id=decision.winner_proposal_id,
            parent_sha=champion.sha,
        )
    write_json(directory / "decision.json", decision.model_dump())
    result = RoundResult(
        round_id=round_id,
        directory=directory,
        champion=champion,
        evidence=evidence,
        candidates=candidates,
        decision=decision,
        selection_reports=reports,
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
        lines += [
            f"### `{p.proposal_id}` — {p.mechanism}",
            "",
            f"- **Hypothesis:** {p.hypothesis}",
            f"- **Prediction (before testing):** {p.predicted_effect.expected_delta_pp:+.1f} pp "
            f"success by fixing `{p.predicted_effect.target_failure}`; possible regressions: "
            f"{'; '.join(p.predicted_effect.possible_regressions) or 'none stated'}",
            f"- **Evidence traces:** {', '.join(p.evidence_trace_ids[:5])}",
            f"- **Edited files:** {', '.join(p.edits)} ({candidate.changed_lines} changed lines)",
            f"- **Outcome:** {'ELIGIBLE' if v.eligible else 'rejected at ' + v.stage}"
            + (f" — {'; '.join(v.reasons)}" if v.reasons else ""),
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
        verdict = "eligible" if v.eligible else f"rejected ({v.stage})"
        lines.append(
            f"| `{v.proposal_id}` | {mechanism[v.proposal_id]} | {pp(v.predicted_delta_pp)} "
            f"| {pp(v.dev_delta_pp)} | {pp(v.selection_delta_pp)} | {ci} | {cost} | {verdict} |"
        )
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


def evolve(
    champion: Harness,
    dev: Dataset,
    selection: Dataset,
    proposer: Proposer,
    gate: GatePolicy,
    *,
    max_rounds: int = 4,
    count: int = 5,
) -> EvolutionResult:
    start = champion
    rounds: list[RoundResult] = []
    for _ in range(max_rounds):
        result = run_round(champion, dev, selection, proposer, gate, count=count)
        rounds.append(result)
        if result.winner is None:
            break
        champion = result.winner
    evolution_id = short_id("evo", start.sha, champion.sha, dev.checksum, selection.checksum)
    directory = artifact_root() / "evolution" / evolution_id
    cumulative = None
    if champion.sha != start.sha:
        cumulative = build_report(
            evaluate(start, selection), evaluate(champion, selection), selection
        )
        report_io.save(cumulative)
    outcome = EvolutionResult(evolution_id, directory, start, champion, rounds, cumulative)
    write_json(
        directory / "summary.json",
        {
            "evolution_id": evolution_id,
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
    (directory / "report.md").write_text(evolution_markdown(outcome))
    return outcome


def evolution_markdown(outcome: EvolutionResult) -> str:
    lines = [
        f"# Evolution run `{outcome.evolution_id}`",
        "",
        f"Start `{outcome.start.short_sha}` -> final `{outcome.final.short_sha}` "
        f"in {len(outcome.rounds)} round(s).",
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
    if outcome.cumulative:
        c = outcome.cumulative
        lines += [
            "",
            f"Cumulative on SELECTION: {c.success_baseline:.3f} -> {c.success_candidate:.3f} "
            f"({c.delta_pp:+.2f} pp, 95% CI [{c.ci95_pp[0]:+.2f}, {c.ci95_pp[1]:+.2f}] pp).",
            "",
            "> SELECTION was reused in every round, so this number is optimistically biased. "
            "Only the sealed holdout check is an unbiased estimate.",
        ]
    else:
        lines += ["", "No candidate was selected. The champion is unchanged."]
    return "\n".join(lines) + "\n"
