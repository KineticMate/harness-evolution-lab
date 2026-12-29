"""``hel`` command line interface. Each stage of the loop is a separate command."""

from __future__ import annotations

import argparse
import math
import shlex
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

from hel.control import release as release_service
from hel.control.policy import OBJECTIVES, load_gate
from hel.control.spend import SpendLimitReached, ledger_scope
from hel.core.adapter import get_adapter
from hel.core.harness import HarnessError, load_harness, resolve_harness
from hel.core.types import RunRecord, Task
from hel.core.util import artifact_root, read_json, repo_root, write_json
from hel.evaluation import report as report_io
from hel.evaluation.compare import build_report, compare_paired
from hel.evaluation.datasets import Dataset, DatasetError, load_dataset, write_dataset
from hel.evaluation.runner import (
    evaluate,
    evaluate_repeats,
    execute,
    load_capsule,
    load_run,
    load_spans,
    summarize,
)
from hel.evaluation.scorers import score_run
from hel.evolution import registry
from hel.evolution.objectives import describe_gain
from hel.evolution.proposer import Proposer
from hel.evolution.recipes import list_recipes, resolve_recipe
from hel.evolution.round import evolve
from hel.evolution.screening import Screening
from hel.evolution.selection import constraint_violations, paired_decision
from hel.replay import engine as replay_engine
from hel.twin.flow import coverage, path_of

DEFAULT_HARNESS = "harnesses/search-agent"
DEFAULT_DATASET = "search-v1"
SINGLE_RUN = -1  # The repeat of `hel run`. Evaluations count theirs from 0.


def _find_task(dataset_id: str, task_id: str) -> tuple[Task, Path]:
    for split in ("dev", "selection"):
        dataset = load_dataset(dataset_id, split)
        for task in dataset.tasks:
            if task.id == task_id:
                return task, dataset.fixture_dir
    raise SystemExit(f"task {task_id!r} not found in dev or selection of {dataset_id}")


def _proposer(harness_adapter: str, name: str, *, model: str | None = None) -> Proposer:
    from hel.adapters import build_proposer

    try:
        return build_proposer(harness_adapter, name, model=model)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None


# ------------------------------------------------------------------ commands


def cmd_dataset_build(args: argparse.Namespace) -> int:
    from hel.adapters.orders import scenarios, scenarios_v2, scenarios_v3
    from hel.adapters.search import dataset_builder, dataset_v2
    from hel.adapters.tau_retail import dataset as tau_retail

    for module in (dataset_builder, dataset_v2, scenarios, scenarios_v2, scenarios_v3, tau_retail):
        catalog, splits = module.build()
        paths = write_dataset(module.DATASET_ID, module.DATASET_VERSION, catalog, splits)
        what = "products" if isinstance(catalog, list) or "products" in catalog else "tools"
        size = len(catalog if isinstance(catalog, list) else catalog.get(what, {}))
        print(f"{module.DATASET_ID}: {size} {what}")
        for split, rows in splits.items():
            families = len({r["family_id"] for r in rows})
            print(f"  {split:<10} {len(rows):>4} tasks in {families:>3} families")
        print(f"  public: {paths['public']}")
        print(f"  sealed: {paths['sealed']} (HEL_SEALED_DIR)")
    return 0


def cmd_harness_validate(args: argparse.Namespace) -> int:
    harness = load_harness(Path(args.path))
    errors = get_adapter(harness.manifest.adapter).validate(harness)
    print(f"Harness: {harness.manifest.harness_id} {harness.manifest.version}")
    print(f"SHA: sha256:{harness.sha}")
    print(f"Mutable files: {', '.join(harness.manifest.allowed_mutations)}")
    for error in errors:
        print(f"ERROR: {error}")
    print("Result: FAIL" if errors else "Result: PASS")
    return 1 if errors else 0


def cmd_run(args: argparse.Namespace) -> int:
    harness = resolve_harness(args.harness)
    task, fixture_dir = _find_task(args.dataset, args.task)
    # A new run of a stochastic agent must not replace a sample of an evaluation.
    stochastic = not get_adapter(harness.manifest.adapter).deterministic
    run = execute(
        task.to_input(),
        harness,
        fixture_dir,
        fixture_id=args.dataset,
        use_cache=False,
        repeat=SINGLE_RUN if stochastic else 0,
        world=task.world,
    )
    score = score_run(task, run)
    print(f"Run: {run.run_id}")
    print(f"Trace: {run.trace_id}")
    print(f"Harness: sha256:{harness.short_sha}")
    print(f"Capsule: {load_capsule(run.run_id).capsule_id}")
    print(f"Status: {run.status}  tool calls: {run.tool_calls}  cost: {run.cost_units:.4g} units")
    print(f"Results: {', '.join(run.output.results) if run.output else '-'}")
    if task.checks:
        _print_world(run)
        print(f"Score: success={score.success} checks passed {score.hit_groups}/{score.n_groups}")
        for failed in score.failed_checks:
            print(f"  FAILED {failed}")
        return 0
    print(
        f"Score: success={score.success} Recall@5={score.recall:.2f} MRR@5={score.mrr:.2f} "
        f"forbidden_hits={score.forbidden_hits}"
    )
    return 0


def _print_world(run: RunRecord) -> None:
    if run.world is None:
        print("World: none (no simulated world in this mode)")
        return
    print(f"World writes: {len(run.world.events)}")
    for event in run.world.events:
        print(f"  {event['seq']}. {event['operation']} {event['table']}/{event['id']}")


def cmd_runs_inspect(args: argparse.Namespace) -> int:
    run = load_run(args.run_id)
    spans = load_spans(args.run_id)
    print(f"Run {run.run_id}  trace {run.trace_id}  task {run.task_id}  mode {run.mode}")
    print(f"Harness sha256:{run.harness_sha[:12]}  fixture sha256:{run.fixture_sha[:12]}")
    depth: dict[str, int] = {}
    for span in spans:
        level = depth.get(span.parent_span_id or "", -1) + 1
        depth[span.span_id] = level
        label = span.operation + (f" [{span.tool_name}]" if span.tool_name else "")
        detail = ""
        if span.operation == "tool.call" and isinstance(span.output, dict):
            detail = f" -> {len(span.output.get('results', []))} results"
        elif isinstance(span.output, dict) and span.operation != "agent.run":
            detail = " -> " + ", ".join(f"{k}={v}" for k, v in list(span.output.items())[:3])
        error = f"  ERROR {span.error_type}" if span.error_type else ""
        print(
            f"{'  ' * level}{span.span_id} {label} "
            f"({span.duration_ms:.1f} ms, {span.cost_units:.2f}u){detail[:110]}{error}"
        )
    print(f"Output: {run.output.results if run.output else run.error}")
    if run.world is not None:
        _print_world(run)
    return 0


def cmd_runs_diff(args: argparse.Namespace) -> int:
    a, b = load_run(args.run_a), load_run(args.run_b)
    print(f"A {a.run_id} harness {a.harness_sha[:12]} | B {b.run_id} harness {b.harness_sha[:12]}")
    ra, rb = (a.output.results if a.output else []), (b.output.results if b.output else [])
    for rank in range(max(len(ra), len(rb))):
        left = ra[rank] if rank < len(ra) else "-"
        right = rb[rank] if rank < len(rb) else "-"
        print(f"  #{rank + 1}: {left:<6} {'==' if left == right else '!='} {right}")
    ops_a = [s.operation for s in load_spans(a.run_id)]
    ops_b = [s.operation for s in load_spans(b.run_id)]
    print(f"Spans A: {' > '.join(ops_a)}")
    print(f"Spans B: {' > '.join(ops_b)}")
    print(f"Cost: {a.cost_units:.2f}u vs {b.cost_units:.2f}u")
    return 0


def cmd_replay_event(args: argparse.Namespace) -> int:
    result = replay_engine.event_playback(args.run_id)
    print(f"Capsule: {result.capsule_id}")
    if result.unsupported:
        print("UNSUPPORTED: adapter cannot replay model calls from a cassette")
        return 2
    print(f"Playback: {result.events} events")
    print(f"External tool calls: {result.live_tool_calls}")
    print(f"Output identical: {result.output_matches}  Trace identical: {result.trace_matches}")
    print(f"Result: {'PASS' if result.passed else 'FAIL'}")
    return 0 if result.passed else 1


def cmd_replay_rerun(args: argparse.Namespace) -> int:
    harness = resolve_harness(args.harness)
    original = load_run(args.run_id)
    rerun = replay_engine.snapshot_rerun(args.run_id, harness)
    print(f"Original: {original.run_id} harness {original.harness_sha[:12]}")
    print(f"Rerun:    {rerun.run_id} harness {rerun.harness_sha[:12]} (same fixture snapshot)")
    print(f"Original results: {original.output.results if original.output else '-'}")
    print(f"Rerun results:    {rerun.output.results if rerun.output else '-'}")
    return 0


def cmd_replay_fork(args: argparse.Namespace) -> int:
    if args.harness is None:  # default: the harness that recorded the run
        harness = load_harness(artifact_root() / load_capsule(args.run_id).harness_snapshot)
    else:
        harness = resolve_harness(args.harness)
    original = load_run(args.run_id)
    fork = replay_engine.checkpoint_fork(args.run_id, harness, args.at)
    print(f"Original: {original.run_id} harness {original.harness_sha[:12]}")
    print(
        f"Fork:     {fork.run_id} harness {fork.harness_sha[:12]} from checkpoint after call "
        f"{args.at} (first {args.at} calls replayed, {fork.live_tool_calls} live)"
    )
    print(f"Status: {fork.status}{f'  {fork.error}' if fork.error else ''}")
    _print_world(fork)
    task, _ = _find_task(load_capsule(args.run_id).fixture_id, original.task_id)
    if task.checks:
        before, after = score_run(task, original), score_run(task, fork)
        print(f"Score: original success={before.success}  fork success={after.success}")
    return 0 if fork.status == "ok" else 1


def cmd_eval_coverage(args: argparse.Namespace) -> int:
    harness = resolve_harness(args.harness)
    adapter = get_adapter(harness.manifest.adapter)
    graph_fn = getattr(adapter, "flow_graph", None)
    if graph_fn is None:
        print(f"error: adapter {adapter.agent_id!r} declares no flow graph", file=sys.stderr)
        return 2
    dataset = load_dataset(args.dataset, args.split)
    scored = evaluate(harness, dataset)
    paths = {s.task.id: path_of(s.run, load_spans(s.run.run_id)) for s in scored}
    report = coverage(graph_fn(), paths)
    print(f"Harness: sha256:{harness.short_sha}  split: {args.split}  scenarios: {len(paths)}")
    print(f"Nodes visited: {report.nodes_visited}/{report.nodes_total}")
    print(f"Edges visited: {report.edges_visited}/{report.edges_total}")
    for a, b in report.untested_edges:
        print(f"  untested: {a} -> {b}")
    for a, b in report.unexpected_edges:
        print(f"  unexpected: {a} -> {b}")
    by_category: dict[str, set[str]] = {}
    for s in scored:
        by_category.setdefault(s.task.category, set()).add(" -> ".join(paths[s.task.id]))
    for category, seen in sorted(by_category.items()):
        print(f"{category}:")
        for path in sorted(seen):
            print(f"  {path}")
    if args.out:
        write_json(Path(args.out), report.to_dict())
        print(f"Report: {args.out}")
    return 0


def cmd_eval_run(args: argparse.Namespace) -> int:
    harness = resolve_harness(args.harness)
    dataset = load_dataset(args.dataset, args.split)
    tasks = dataset.tasks[: args.limit] if args.limit else dataset.tasks
    scored = evaluate(harness, dataset, tasks)
    print(f"Harness: sha256:{harness.short_sha}  split: {args.split}")
    for key, value in summarize(scored).items():
        print(f"{key}: {value}")
    errors = [s for s in scored if s.run.status != "ok"]
    print(f"runs_with_errors: {len(errors)}")
    return 1 if errors else 0


def cmd_eval_noise(args: argparse.Namespace) -> int:
    """A/A test: the same harness run twice. Any difference is run-to-run noise."""
    harness = resolve_harness(args.harness)
    dataset = load_dataset(args.dataset, args.split)
    adapter = get_adapter(harness.manifest.adapter)
    if args.trials < 1:
        raise SystemExit("--trials must be positive")
    if args.trials > 1 or args.out:
        from hel.evaluation.noise import calibrate_noise

        calibration = calibrate_noise(harness, dataset, load_gate(), trials=args.trials)
        print(f"A/A trials: {args.trials}, repeats per side: {calibration.repeats_per_side}")
        print(f"False constraint rejection rate: {calibration.false_constraint_rejection_rate:.1%}")
        print(f"Mean absolute delta: {calibration.mean_absolute_delta_pp:.2f} pp")
        print(f"Mean flip rate: {calibration.mean_flip_rate:.1%}")
        if args.out:
            write_json(Path(args.out), calibration.to_dict())
        return 0
    first = evaluate_repeats(harness, dataset)
    second = evaluate_repeats(harness, dataset, offset=adapter.repeats)
    report = build_report(first, second, dataset, deterministic=adapter.deterministic)
    flips = report.wins + report.losses
    print(
        f"Harness: sha256:{harness.short_sha}  split: {args.split}  tasks: {report.n_tasks}  "
        f"runs per task and side: {report.n_runs_per_task}"
    )
    violations = constraint_violations(report, load_gate().selection)
    print(f"Gate verdict on this identical pair: {violations or 'no violation'}")
    print(f"Run A success: {report.success_baseline:.3f}")
    print(f"Run B success: {report.success_candidate:.3f}")
    print(
        f"A/A delta: {report.delta_pp:+.2f} pp, 95% CI [{report.ci95_pp[0]:+.2f}, "
        f"{report.ci95_pp[1]:+.2f}] pp"
    )
    print(
        f"Tasks whose pass rate differs: {flips}/{report.n_tasks} "
        f"({100 * flips / max(1, report.n_tasks):.1f}%)"
    )
    print("A real improvement has to be clearly larger than this.")
    return 0


def cmd_eval_compare(args: argparse.Namespace) -> int:
    baseline, candidate = resolve_harness(args.baseline), resolve_harness(args.candidate)
    dataset = load_dataset(args.dataset, args.split)
    gate = load_gate(objective=args.objective).selection
    report = compare_paired(baseline, candidate, dataset)
    directory = report_io.save(report)
    decision, reasons = paired_decision(report, gate)
    print(f"Objective: {gate.objective}   {describe_gain(report, gate.objective)}")
    print(f"Experiment: {report.experiment_id}")
    print(f"Tasks: {report.n_tasks} in {report.n_families} families")
    print(f"Baseline success: {report.success_baseline:.3f}")
    print(f"Candidate success: {report.success_candidate:.3f}")
    print(
        f"Delta: {report.delta_pp:+.2f} pp, 95% CI [{report.ci95_pp[0]:+.2f}, "
        f"{report.ci95_pp[1]:+.2f}] pp"
    )
    print(f"Cost multiplier: {report.cost_multiplier:.2f}")
    print(f"Critical regressions: {len(report.critical_regressions)}")
    for reason in reasons:
        print(f"  - {reason}")
    print(f"Decision: {decision}")
    print(f"Report: {directory / 'report.md'}")
    return 0


def _first_families(dataset: Dataset, per_category: int) -> Dataset:
    """A balanced pilot: the first ``per_category`` families of every category."""
    families: dict[str, list[str]] = {}
    for task in dataset.tasks:
        seen = families.setdefault(task.category, [])
        if task.family_id not in seen:
            seen.append(task.family_id)
    keep = {f for seen in families.values() for f in sorted(seen)[:per_category]}
    return replace(dataset, tasks=[t for t in dataset.tasks if t.family_id in keep])


def cmd_eval_tiers(args: argparse.Namespace) -> int:
    """The same harness pair on several solver models: does the harness still help?"""
    from hel.evaluation import tiers
    from hel.mcp.service import ToolRefused, spend_guard

    baseline, candidate = resolve_harness(args.baseline), resolve_harness(args.candidate)
    dataset = load_dataset(args.dataset, args.split)
    if args.families:
        dataset = _first_families(dataset, args.families)
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    try:
        if args.estimate:
            rows = tiers.estimate(baseline, candidate, dataset, models)
            print(f"Tasks: {len(dataset.tasks)}  split: {args.split}  no model is called")
            for row in rows:
                usd = "no recorded run to price from" if row.usd is None else f"USD {row.usd:.2f}"
                print(f"{row.model}: {row.runs - row.recorded} of {row.runs} runs to make, {usd}")
            known = [row.usd for row in rows if row.usd is not None]
            if len(known) < len(rows):
                print("Estimated total: unknown. Run the pair once on its own model first.")
            else:
                print(f"Estimated total: USD {sum(known):.2f} (same token usage per run assumed)")
            return 0
        adapter = get_adapter(baseline.manifest.adapter)
        with spend_guard(adapter, args.max_usd) as meter:
            study, reports = tiers.tier_study(baseline, candidate, dataset, models)
    except (tiers.TierError, ToolRefused) as exc:
        raise SystemExit(str(exc)) from exc
    spend = meter.report()
    if spend.get("live_model"):
        print(f"Spend: USD {spend['spent_usd']:.3f} of {spend['cap_usd']:.2f}")
    if spend.get("cap_reached") or spend.get("unpriced_models"):
        print("INCOMPLETE: the spend cap was reached or a model has no price.")
        print("Runs after that ended in error, so nothing was saved. Finished runs are")
        print("on record: raise --max-usd and run again to pay only for the rest.")
        return 1
    directory = artifact_root() / "studies" / study.study_id
    for model, report in reports.items():
        report_io.save(report, directory / model)
    write_json(directory / "study.json", study.model_dump())
    (directory / "study.md").write_text(tiers.markdown(study))
    print(tiers.markdown(study))
    print(f"Study: {directory / 'study.md'}")
    return 0


def recorded_agent_spend() -> float:
    """USD of every recorded run in the artifact store (cached runs cost nothing again)."""
    total = 0.0
    for path in (artifact_root() / "runs").glob("*/run.json"):
        total += float(read_json(path).get("cost_units", 0.0))
    return total


def cmd_evolve(args: argparse.Namespace) -> int:
    harness = resolve_harness(args.harness)
    strategy = args.strategy or "full"
    keep = args.keep if args.keep is not None else 2
    seed = args.seed if args.seed is not None else 0
    proposer_name = args.proposer or "heuristic"
    if min(keep, args.candidates, args.rounds, args.patience) < 1:
        raise SystemExit("keep, candidates, rounds and patience must be positive")
    gate = load_gate(objective=args.objective)
    if proposer_name == "evidence-ranked" and gate.selection.objective != "quality":
        raise SystemExit("--proposer evidence-ranked supports quality only")
    if args.probe_dev and (
        args.recipe
        or proposer_name not in ("heuristic", "evidence-ranked")
        or not get_adapter(harness.manifest.adapter).deterministic
    ):
        raise SystemExit("--probe-dev requires a deterministic adapter and an offline proposer")
    if (
        strategy in ("staged", "hybrid", "adaptive")
        and not get_adapter(harness.manifest.adapter).deterministic
    ):
        raise SystemExit("Staged screening requires a deterministic adapter")
    if args.budget_usd is not None and (not math.isfinite(args.budget_usd) or args.budget_usd <= 0):
        raise SystemExit("--budget-usd must be finite and positive")
    legacy_flags = (args.strategy, args.keep, args.seed, args.proposer, args.proposer_model)
    if args.recipe and any(value is not None for value in legacy_flags):
        raise SystemExit(
            "--recipe cannot be combined with --strategy, --keep, --seed, --proposer "
            "or --proposer-model"
        )
    try:
        if args.recipe:
            proposer, recipe = resolve_recipe(
                args.recipe, harness.manifest.adapter, _proposer, budget_usd=args.budget_usd
            )
            screening = recipe.recipe.screening
        else:
            proposer = _proposer(harness.manifest.adapter, proposer_name, model=args.proposer_model)
            recipe = None
            screening = Screening(
                cast(
                    Literal["full", "predicted", "random", "staged", "hybrid", "adaptive"], strategy
                ),
                keep,
                seed,
            )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if (
        screening.strategy in ("staged", "predicted", "adaptive")
        and gate.selection.objective != "quality"
    ):
        raise SystemExit("Use --strategy full, random or hybrid for non-quality objectives")
    if args.tie_pairs < 0 or (args.tie_pairs and screening.strategy != "adaptive"):
        raise SystemExit("--tie-pairs requires --strategy adaptive and a nonnegative count")
    if args.min_progress_pp is not None and (
        gate.selection.objective != "quality" or not 0 < args.min_progress_pp <= 100
    ):
        raise SystemExit("--min-progress-pp requires quality and a value in (0, 100]")
    print(f"Objective: {gate.selection.objective}")
    outcome = evolve(
        harness,
        load_dataset(args.dataset, "dev"),
        load_dataset(args.dataset, "selection"),
        proposer,
        gate,
        compose=args.compose,
        probe_dev=args.probe_dev,
        max_rounds=args.rounds,
        count=args.candidates,
        screening=screening,
        budget_usd=args.budget_usd,
        patience=args.patience,
        tie_pairs=args.tie_pairs,
        min_progress_pp=args.min_progress_pp,
        resume=args.resume,
        recipe=recipe,
    )
    for n, result in enumerate(outcome.rounds, 1):
        d = result.decision
        print(f"Round {n}: champion {result.champion.short_sha} -> {d.decision}")
        for v in d.verdicts:
            sel = "-" if v.selection_delta_pp is None else f"{v.selection_delta_pp:+.1f} pp"
            mark = (
                "DEV probe"
                if v.stage == "dev_probe"
                else "screened out"
                if v.stage == "screened_out"
                else "eligible"
                if v.eligible
                else f"rejected at {v.stage}"
            )
            if args.probe_dev:
                dev_report = result.dev_reports.get(v.proposal_id)
                gain = describe_gain(dev_report, d.objective) if dev_report else ""
                print(f"  {v.proposal_id}  DEV  {mark} {gain}".rstrip())
                continue
            paired = result.selection_reports.get(v.proposal_id)
            gain = describe_gain(paired, d.objective) if paired and d.objective != "quality" else ""
            print(f"  {v.proposal_id}  SELECTION {sel:>9}  {mark} {gain}".rstrip())
        print(f"  {d.rationale}")
        print(f"  report: {result.directory / 'report.md'}")
    print(f"Final harness: sha256:{outcome.final.short_sha}")
    if args.resume:
        audit = read_json(outcome.directory / "resume.json")
        print(f"Resumed {audit['accepted']} compatible DEV attempts")
    spend = outcome.directory / "spend.json"
    if spend.is_file():
        costs = read_json(spend)
        print(
            f"API-equivalent usage: USD {costs['estimated_usage_usd']:.6f}  "
            f"unknown cost bound: USD {costs['unknown_bound_usd']:.6f}  ledger: {spend}"
        )
    if outcome.incomplete_reason:
        print(f"Decision: INCOMPLETE ({outcome.incomplete_reason})")
        print(f"Evolution report: {outcome.directory / 'report.md'}")
        return 2
    if outcome.final.sha == outcome.start.sha:
        print("Decision: NO_CHANGE")
    else:
        print(
            f"Next: hel release check --candidate {outcome.final.short_sha} "
            f"--baseline {outcome.start.short_sha} --dataset {shlex.quote(args.dataset)}"
        )
    print(f"Evolution report: {outcome.directory / 'report.md'}")
    return 0


def cmd_recipes(_: argparse.Namespace) -> int:
    """List the trusted evolution recipes available in this build."""

    for recipe in list_recipes():
        print(f"{recipe.identifier}\tproposer={recipe.proposer}\t{recipe.description}")
        print(
            f"  screening={recipe.screening.strategy} keep={recipe.screening.keep} "
            f"seed={recipe.screening.seed}"
        )
        operators = recipe.operators.describe()
        print(
            "  operators="
            f"parent={operators['parent']} rank={operators['rank']} "
            f"stop={operators['stop']} critic={operators['critic']}"
        )
        if recipe.requires_budget:
            print("  requires --budget-usd")
    return 0


def cmd_release_check(args: argparse.Namespace) -> int:
    baseline, candidate = resolve_harness(args.baseline), resolve_harness(args.candidate)
    try:
        record = release_service.request_release(baseline, candidate, args.dataset, load_gate())
    except release_service.ReleaseError as exc:
        print(f"Release check failed: {exc}")
        return 1
    h = record.holdout
    print(f"Release: {record.release_id}")
    print(f"Sealed holdout: {h.n_tasks} tasks in {h.n_families} families (aggregates only)")
    print(f"Success: {h.success_baseline:.3f} -> {h.success_candidate:.3f} ({h.delta_pp:+.2f} pp)")
    print(f"95% CI: [{h.ci95_pp[0]:+.2f}, {h.ci95_pp[1]:+.2f}] pp")
    for name, stratum in h.per_stratum.items():
        print(
            f"  {name}: {stratum.success_baseline:.3f} -> {stratum.success_candidate:.3f} "
            f"({stratum.delta_pp:+.2f} pp, 95% CI [{stratum.ci95_pp[0]:+.2f}, "
            f"{stratum.ci95_pp[1]:+.2f}] pp, {stratum.n} tasks)"
        )
    print(f"Holdout checks used: {record.queries_used}/{record.queries_budget}")
    for reason in record.reasons:
        print(f"  - {reason}")
    print(f"Status: {record.status}")
    print(f"PR body: {release_service.release_dir(record.release_id) / 'PR_BODY.md'}")
    return 0 if record.passed else 1


def cmd_release_approve(args: argparse.Namespace) -> int:
    try:
        harness = release_service.approve(args.release_id, args.reviewer, Path(args.target))
    except release_service.ReleaseError as exc:
        print(f"Refused: {exc}")
        return 1
    print(f"Promoted sha256:{harness.short_sha} into {args.target} (reviewer: {args.reviewer})")
    print("Nothing was committed or deployed. Review `git diff`, then commit.")
    return 0


def cmd_release_rollback(args: argparse.Namespace) -> int:
    try:
        harness = release_service.rollback(args.release_id, Path(args.target), args.reason)
    except release_service.ReleaseError as exc:
        print(f"Refused: {exc}")
        return 1
    print(f"Rolled back to sha256:{harness.short_sha} in {args.target}")
    return 0


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid int value: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be a positive integer, got {value}")
    return value


# Exit codes of `hel release shadow`, so a scheduler can act on the verdict.
SHADOW_EXIT = {"PASS": 0, "ROLLED_BACK": 1, "NEEDS_MORE_TRAFFIC": 3, "ROLLBACK_FAILED": 4}


def cmd_release_shadow(args: argparse.Namespace) -> int:
    from hel.control import shadow

    try:
        report = shadow.run_shadow(
            args.release_id, load_gate().shadow, requests=args.requests, seed=args.seed
        )
    except shadow.ShadowError as exc:
        print(f"Refused: {exc}")
        return 1
    s = report.stream
    print(f"Release: {report.release_id}  shadow run: {report.shadow_id}")
    print(
        f"Champion sha256:{report.champion_sha[:12]} vs previous sha256:{report.previous_sha[:12]}"
    )
    print(
        f"Traffic: {report.n_requests} requests from {s['n_sources']} DEV sources ({s['source']})"
    )
    for arm in ("previous", "champion"):
        counts = ", ".join(f"{k} {v}" for k, v in sorted(report.status_counts[arm].items()))
        print(f"  {arm:<9} {counts}")
    print(f"New failed runs: {len(report.new_failed_runs)}")
    print(f"New unsafe writes: {len(report.new_unsafe_writes)} request(s)")
    for request_id, signals in list(report.new_unsafe_writes.items())[:5]:
        print(f"  {request_id}: {', '.join(signals)}")
    if report.shared_unsafe_writes:
        print(f"Unsafe writes made by both harnesses: {report.shared_unsafe_writes} request(s)")
    judged = "" if report.rates_judged else " (not judged below min_requests)"
    cost, p95 = report.cost_multiplier, report.p95_latency_multiplier
    print(f"Cost: {cost:.2f}x  p95 latency: {p95:.2f}x{judged}")
    for breach in report.breaches:
        print(f"  - {breach}")
    print(f"Shadow: {report.verdict}")
    if report.verdict == "ROLLED_BACK":
        print(f"Restored sha256:{report.previous_sha[:12]} in {report.target}; see `hel registry`.")
    elif report.verdict == "ROLLBACK_FAILED":
        print(f"Rollback failed: {report.rollback_error}")
        print(
            f"Nothing was restored in {report.target}: the breaches above still need "
            f"action by hand (previous champion sha256:{report.previous_sha[:12]})."
        )
    return SHADOW_EXIT[report.verdict]


def cmd_registry(args: argparse.Namespace) -> int:
    for event in registry.history():
        extra = {k: v for k, v in event.items() if k not in ("at", "harness_sha", "status")}
        print(f"{event['at']}  {event['harness_sha'][:12]}  {event['status']:<14} {extra}")
    return 0


def cmd_dashboard_build(args: argparse.Namespace) -> int:
    from hel.dashboard import build

    out = Path(args.out) if args.out else artifact_root() / "dashboard"
    try:
        result = build(artifact_root(), out, all_runs=args.all_runs)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Dashboard: {result.out / 'index.html'}")
    print(f"Pages: {result.pages} ({result.runs} run traces, {result.diffs} run diffs)")
    if result.problems:
        print(f"Unreadable artifacts skipped: {len(result.problems)}")
    return 0


def cmd_mcp_serve(args: argparse.Namespace) -> int:
    try:
        from hel.mcp.server import main as serve
    except ImportError as exc:
        print(f"error: {exc}; install the extra: pip install -e '.[mcp]'", file=sys.stderr)
        return 2
    return serve(["--root", args.root] if args.root else [])


# ------------------------------------------------------------------ parser


def cmd_runtime(args: argparse.Namespace) -> int:
    import json

    from hel.runtime.orders import record, replay, summary
    from hel.runtime.trace import inspect_trace, save_trace

    try:
        if args.operation in ("evolve", "audit-evolution"):
            from hel.evolution import runtime_search

            data = (
                runtime_search.run(args.path)
                if args.operation == "evolve"
                else runtime_search.audit(args.path)
            )
        elif args.operation in ("demo", "audit-demo"):
            from hel.runtime.operations import demo

            data = demo.run(args.path) if args.operation == "demo" else demo.audit(args.path)
        elif args.operation in ("study", "audit"):
            from hel.runtime import study

            data = study.run(args.path) if args.operation == "study" else study.audit(args.path)
        elif args.operation == "inspect":
            data = inspect_trace(args.path)
        elif args.operation == "record":
            trace = record(faulty=args.faulty)
            data = {**summary(trace), "sha256": save_trace(args.path, trace)}
        else:
            data = summary(replay(args.path))
        print(json.dumps(data, sort_keys=True, indent=2))
    except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
        # Never echo untrusted records or validation inputs.
        print(f"runtime {args.operation} failed ({type(exc).__name__})", file=sys.stderr)
        return 2
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from hel import demo

    data = demo.data_path(repo_root())
    if data is None:
        print("The HEL demo evidence is unavailable in this installation.", file=sys.stderr)
        return 2
    try:
        if args.example == "tickets":
            demo.tickets(data)
        else:
            demo.evolution(data)
    except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
        print(f"Demo evidence check failed ({type(exc).__name__})", file=sys.stderr)
        return 2
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    """Copy the bundled public lab into one safe, empty destination."""
    from hel.core.lab import LAB_DIRS, is_lab, seed_lab

    root = Path(args.directory).expanduser().resolve()
    if root.exists() and not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2
    try:
        created = seed_lab(root)
    except OSError as exc:
        print(f"Could not initialize {root}: {exc}", file=sys.stderr)
        return 2
    if created:
        print(f"Initialized HEL lab at {root}")
        print(f"Next: cd {shlex.quote(str(root))} && hel eval smoke")
        return 0
    if is_lab(root):
        print(f"error: {root} is already a HEL lab; no files were changed", file=sys.stderr)
    else:
        print(
            f"error: {root} is not empty; choose an empty directory for a new HEL lab "
            f"({', '.join(LAB_DIRS)})",
            file=sys.stderr,
        )
    return 2


def cmd_check(args: argparse.Namespace) -> int:
    from hel.check.command import check
    from hel.check.versions import Request

    request = Request(args.old, args.old_file, args.new_file)
    return check(request, yes=args.yes, as_json=args.json, fail_on=args.fail_on)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hel", description="Harness Evolution Lab")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(
        parent: Any, name: str, func: Callable[[argparse.Namespace], int], help_: str
    ) -> argparse.ArgumentParser:
        p: argparse.ArgumentParser = parent.add_parser(name, help=help_)
        p.set_defaults(func=func)
        return p

    def group(name: str, help_: str) -> Any:
        g = sub.add_parser(name, help=help_)
        return g.add_subparsers(dest="subcommand", required=True)

    demo = add(sub, "demo", cmd_demo, "replay the bundled offline helpdesk examples")
    demo.add_argument("example", nargs="?", choices=("evolution", "tickets"), default="evolution")

    init = add(sub, "init", cmd_init, "copy the bundled example lab into an empty directory")
    init.add_argument("directory", nargs="?", default=".")

    own = add(sub, "check", cmd_check, "did the last edit to your own agent help? (preview)")
    own.add_argument(
        "--old",
        metavar="REVISION",
        help="the old version: a commit, a tag, or a branch, which means the commit where your "
        "work left it (default: the last commit)",
    )
    own.add_argument(
        "--old-file",
        metavar="PATH",
        help="compare two versions of one file, also without git: this one takes the place of "
        "--new-file in the old version",
    )
    own.add_argument(
        "--new-file", metavar="PATH", help="the file of the project that --old-file belongs to"
    )
    own.add_argument("--yes", action="store_true", help="start without asking")
    own.add_argument("--json", action="store_true", help="print one JSON object")
    own.add_argument(
        "--fail-on",
        choices=["worse"],
        help="end with exit code 0 also for NOT ENOUGH EVIDENCE, and with 1 only for WORSE. "
        "Without a verdict it is still 2",
    )

    dataset = group("dataset", "dataset registry")
    add(dataset, "build", cmd_dataset_build, "generate the synthetic benchmarks")

    harness = group("harness", "harness manifests")
    add(harness, "validate", cmd_harness_validate, "validate a harness directory").add_argument(
        "path", nargs="?", default=DEFAULT_HARNESS
    )

    run = add(sub, "run", cmd_run, "run one task and record a trace and capsule")
    run.add_argument("--task", required=True)
    run.add_argument("--harness", default=DEFAULT_HARNESS)
    run.add_argument("--dataset", default=DEFAULT_DATASET)

    runs = group("runs", "inspect recorded runs")
    add(runs, "inspect", cmd_runs_inspect, "print the span tree").add_argument("run_id")
    diff = add(runs, "diff", cmd_runs_diff, "compare two runs")
    diff.add_argument("run_a")
    diff.add_argument("run_b")

    replay = group("replay", "replay recorded runs")
    add(replay, "event", cmd_replay_event, "replay from the tool cassette").add_argument("run_id")
    rerun = add(replay, "rerun", cmd_replay_rerun, "rerun on the same fixture snapshot")
    rerun.add_argument("run_id")
    rerun.add_argument("--harness", default=DEFAULT_HARNESS)
    fork = add(replay, "fork", cmd_replay_fork, "resume a stateful run from a checkpoint")
    fork.add_argument("run_id")
    fork.add_argument("--at", type=int, required=True, help="calls to replay first")
    fork.add_argument("--harness", default=None, help="default: the run's own harness")

    evaluation = group("eval", "evaluation")
    for name, limit, help_ in (("smoke", 10, "quick DEV sanity run"), ("run", 0, "full split")):
        p = add(evaluation, name, cmd_eval_run, help_)
        p.add_argument("--harness", default=DEFAULT_HARNESS)
        p.add_argument("--dataset", default=DEFAULT_DATASET)
        p.add_argument("--split", default="dev", choices=["dev", "selection"])
        p.add_argument("--limit", type=int, default=limit)
        p.add_argument("--budget-usd", type=float)
    noise = add(evaluation, "noise", cmd_eval_noise, "A/A run-to-run noise of one harness")
    noise.add_argument("--trials", type=int, default=1, help="disjoint A/A pairs")
    noise.add_argument("--out", help="write calibration as JSON")
    noise.add_argument("--harness", default=DEFAULT_HARNESS)
    noise.add_argument("--dataset", default=DEFAULT_DATASET)
    noise.add_argument("--split", default="dev", choices=["dev", "selection"])
    cov = add(evaluation, "coverage", cmd_eval_coverage, "flow-graph coverage of a split")
    cov.add_argument("--harness", default="harnesses/orders-agent")
    cov.add_argument("--dataset", default="orders-v1")
    cov.add_argument("--split", default="dev", choices=["dev", "selection"])
    cov.add_argument("--out", default=None, help="write the report as JSON")
    compare = add(evaluation, "compare", cmd_eval_compare, "paired baseline vs candidate")
    compare.add_argument("--objective", choices=OBJECTIVES)
    compare.add_argument("--baseline", default=DEFAULT_HARNESS)
    compare.add_argument("--candidate", required=True)
    compare.add_argument("--dataset", default=DEFAULT_DATASET)
    compare.add_argument("--split", default="selection", choices=["dev", "selection"])

    tier = add(evaluation, "tiers", cmd_eval_tiers, "one harness pair on several models")
    tier.add_argument("--baseline", required=True)
    tier.add_argument("--candidate", required=True)
    tier.add_argument("--dataset", default=DEFAULT_DATASET)
    tier.add_argument("--split", default="selection", choices=["dev", "selection"])
    tier.add_argument(
        "--models", required=True, help="comma-separated model ids, the reference first"
    )
    tier.add_argument(
        "--families", type=int, default=0, help="pilot: first N families per category"
    )
    tier.add_argument("--max-usd", type=float, default=None, help="spend cap for this study")
    tier.add_argument(
        "--estimate", action="store_true", help="price the study from recorded runs; no calls"
    )
    for command in (noise, compare, run, rerun, fork):
        command.add_argument("--budget-usd", type=float, help="cap on API-equivalent usage")

    evo = add(sub, "evolve", cmd_evolve, "diagnose, propose, test and select")
    evo.add_argument(
        "--objective",
        choices=OBJECTIVES,
        help="goal fixed before DEV (default from release_gate.yaml)",
    )
    evo.add_argument(
        "--compose",
        action="store_true",
        help="try bounded pairs of disjoint edits using DEV history",
    )
    evo.add_argument(
        "--probe-dev",
        action="store_true",
        help="one offline pass to test reachable gains, without SELECTION",
    )
    evo.add_argument("--harness", default=DEFAULT_HARNESS)
    evo.add_argument("--dataset", default=DEFAULT_DATASET)
    evo.add_argument("--rounds", type=int, default=4)
    evo.add_argument("--candidates", type=int, default=5)
    evo.add_argument(
        "--strategy",
        choices=["full", "predicted", "random", "staged", "hybrid", "adaptive"],
        default=None,
    )
    evo.add_argument(
        "--tie-pairs",
        type=int,
        default=0,
        help="extra DEV candidate-task pairs per round for adaptive cutoff ties",
    )
    evo.add_argument(
        "--min-progress-pp",
        type=float,
        default=None,
        help="stop if net DEV quality gain over the patience window is below this many pp",
    )
    evo.add_argument("--keep", type=int, default=None, help="finalists for non-full screening")
    evo.add_argument("--seed", type=int, default=None, help="screening seed")
    evo.add_argument(
        "--proposer", default=None, help="e.g. heuristic or evidence-ranked (search quality)"
    )
    evo.add_argument(
        "--proposer-model",
        default=None,
        help="override model id for llm or opro proposers",
    )
    evo.add_argument("--recipe", default=None, help="trusted recipe, see `hel recipes`")
    evo.add_argument("--patience", type=int, default=2, help="rounds without a winner")
    evo.add_argument(
        "--budget-usd",
        type=float,
        default=None,
        help="reserve estimated USD before each paid operation (agent + proposer)",
    )

    add(sub, "recipes", cmd_recipes, "list trusted evolution recipes")
    evo.add_argument(
        "--resume", action="store_true", help="start from attempts recorded by earlier runs"
    )

    rel = group("release", "sealed holdout, approval, rollback")
    check = add(rel, "check", cmd_release_check, "run the sealed holdout for one candidate")
    check.add_argument("--baseline", default=DEFAULT_HARNESS)
    check.add_argument("--candidate", required=True)
    check.add_argument("--dataset", default=DEFAULT_DATASET)
    approve = add(rel, "approve", cmd_release_approve, "human approval: apply to working tree")
    approve.add_argument("release_id")
    approve.add_argument("--reviewer", required=True)
    approve.add_argument("--target", default=DEFAULT_HARNESS)
    rollback = add(rel, "rollback", cmd_release_rollback, "restore the previous champion")
    rollback.add_argument("release_id")
    rollback.add_argument("--target", default=DEFAULT_HARNESS)
    rollback.add_argument("--reason", default="manual rollback")
    shadow = add(rel, "shadow", cmd_release_shadow, "shadow-run a promoted release, auto-rollback")
    shadow.add_argument("release_id")
    shadow.add_argument("--requests", type=_positive_int, default=100, help="traffic stream size")
    shadow.add_argument("--seed", type=int, default=0, help="traffic generator seed")

    add(sub, "registry", cmd_registry, "print the harness audit log")

    dash = group("dashboard", "static HTML dashboard over the artifact store")
    dash_build = add(dash, "build", cmd_dashboard_build, "write a self-contained HTML site")
    dash_build.add_argument("--out", default=None, help="default: artifacts/dashboard")
    dash_build.add_argument(
        "--all-runs",
        action="store_true",
        help="render every recorded run and every experiment pair, not only changed ones",
    )

    runtime = group("runtime", "offline agent runtime traces and studies")
    for operation in ("study", "audit", "demo", "audit-demo", "evolve", "audit-evolution"):
        command = add(
            runtime, operation, cmd_runtime, f"{operation} a local runtime evidence directory"
        )
        command.set_defaults(operation=operation)
        command.add_argument("path", type=Path)
    for operation in ("record", "inspect", "replay"):
        command = add(runtime, operation, cmd_runtime, f"{operation} a local runtime trace")
        command.set_defaults(operation=operation)
        command.add_argument("path", type=Path)
        if operation == "record":
            command.add_argument("--faulty", action="store_true", help="simulate a false receipt")
    mcp = group("mcp", "Model Context Protocol server for coding agents")
    serve = add(mcp, "serve", cmd_mcp_serve, "serve the lab's tools over stdio")
    serve.add_argument("--root", default=None, help="lab root (default: HEL_ROOT or cwd)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if hasattr(args, "budget_usd") and args.func is not cmd_evolve:
            cap = args.budget_usd
            if cap is not None and (not math.isfinite(cap) or cap <= 0):
                raise SystemExit("--budget-usd must be finite and positive")
            directory = artifact_root() / "spend" / f"cli_{uuid4().hex}"
            with ledger_scope(cap, directory):
                return int(args.func(args))
        return int(args.func(args))
    except SpendLimitReached as exc:
        print(f"INCOMPLETE: {exc}", file=sys.stderr)
        return 2
    except (HarnessError, DatasetError, replay_engine.ReplayError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
