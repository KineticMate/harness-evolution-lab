"""Follow the first DEV trace cited by the selected Orders change. Run from a checkout."""

from pathlib import Path

from hel.adapters.orders.proposer import HeuristicOrdersProposer
from hel.control.policy import load_gate
from hel.core.harness import load_harness
from hel.core.types import RunRecord
from hel.evaluation.datasets import load_dataset
from hel.evaluation.runner import evaluate
from hel.evaluation.scorers import score_run
from hel.evolution.round import run_round
from hel.replay.engine import checkpoint_fork, event_playback


def writes(run: RunRecord) -> str:
    if run.world is None:
        raise RuntimeError("Missing world state")
    return " -> ".join(event["operation"] for event in run.world.events)


def main() -> None:
    base = load_harness(Path("tests/fixtures/orders-agent-v0.1.0"))
    dev = load_dataset("orders-v1", "dev")
    selection = load_dataset("orders-v1", "selection")
    result = run_round(base, dev, selection, HeuristicOrdersProposer(), load_gate())
    chosen = result.decision.winner_proposal_id
    if chosen is None or result.winner is None:
        raise RuntimeError(result.decision.rationale)

    # Follow the evidence back to a real failing input. No task ID or patch is supplied.
    edit = next(c.proposal for c in result.candidates if c.proposal.proposal_id == chosen)
    trace = edit.evidence_trace_ids[0]
    before = next(row for row in evaluate(base, dev) if row.run.trace_id == trace)
    playback = event_playback(before.run.run_id)
    if not playback.passed:
        raise RuntimeError("Recorded execution did not replay")

    # Reuse every call up to the original stop. Only the continuation runs on the copy.
    after = checkpoint_fork(before.run.run_id, result.winner, at=before.run.tool_calls)
    score = score_run(before.task, after)
    report = result.selection_reports[chosen]
    print(f"DEV trace   {trace}   {edit.predicted_effect.target_failure}")
    print(f"Before      {writes(before.run)}   {before.score.hit_groups}/{before.score.n_groups}")
    print(f"Replay      {playback.live_tool_calls} live calls")
    print(f"Selected    {edit.mechanism}   ({len(result.candidates)} proposals)")
    print(f"Fork        {writes(after)}   {score.hit_groups}/{score.n_groups}")
    print(
        f"SELECTION   {report.delta_pp:+.1f} pp on {report.n_tasks} tasks "
        f"in {report.n_families} families"
    )
    print(f"Paired      {report.wins} wins, {report.losses} losses, {report.ties} ties")
    print(f"Review      {result.directory / 'report.md'}")
    if before.score.success or not score.success:
        raise RuntimeError("Expected the selected change to repair the cited failure")


if __name__ == "__main__":
    main()
