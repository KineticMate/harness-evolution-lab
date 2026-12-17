"""Reproduce the deterministic P1 study from the repository root without paid calls."""

from __future__ import annotations

import argparse
import os
from collections import Counter
from pathlib import Path
from typing import Any

from hel.adapters.orders.proposer import HeuristicOrdersProposer
from hel.adapters.search.proposer import HeuristicSearchProposer
from hel.control.policy import load_gate
from hel.core.harness import load_harness
from hel.core.util import canonical_json, sha256_text, write_json
from hel.evaluation.datasets import load_dataset
from hel.evaluation.runner import evaluate
from hel.evolution.operators import OperatorPlan
from hel.evolution.recipes import Recipe, ResolvedRecipe
from hel.evolution.round import evolve
from hel.evolution.screening import Screening, screen
from hel.evolution.selection import decide

POLICIES = ("first", "predicted", "random", "staged")
REFERENCE_OPERATORS = OperatorPlan(rank="source")
FROZEN_POOL_LINES = {
    "search": (
        (
            "prop_7e0e0932ec54 c06a580c1c3f00afebc53987d21962d01cf0083c7438f2a2b88e2988b79910e1",
            "prop_47bace9a9fb5 e85ec0e84af3a76b23a42f9a2aa250ae533b19d4ff37289b4896433c729e3a4d",
            "prop_cbaf0d4a5ae3 b04a0a9ba080466903ddc10eed5ea97995de0cad027fb7dc250b885752599f21",
            "prop_debfad7ab9f4 2315764fb5bf8e323c5285c1457d41de048dfbfebef7f66135b621d09b470d40",
            "prop_87a21a00d4b5 2dd09912c90b96bac55eef02b7ece7ef8710be1af4ae49bf5bd0fa4e06e25940",
        ),
        (
            "prop_650a54fcdc51 b40f21d2276d87e4d431d1fe7606c2219ff4417705c71f9926862b2eae975f9f",
            "prop_8141b76b7600 d3f33bc3404b392703cde15a75ad9066dfa4801bc6c3365ea6f5b0afffa1cb38",
            "prop_d8f9e409d578 6e138254c2d2bee650b16f5c46015eb3fa8591261e13acd107aeb37e858b3d26",
            "prop_e2adf47034a7 e8da0c94575dc4165524423c28cb7345a7809d9449bab70d8f3e6d3621243087",
        ),
    ),
    "orders": (
        (
            "prop_80fbdfdc5dbf 293a74f4745b84fd93e979529263aa75fa6ba459071637876dfa52cd2b687641",
            "prop_2d1eda8f6251 1441099ea2a495453bcaac3c8c448c94a7ac4741d970a4a1c2d4b11e298cd073",
            "prop_8650c60b72a9 f9fe7f0d22d293ab022ab147a0e0df08db606fce2f4306e26da6c238f64cb824",
            "prop_1240b7555151 2a953fb860a8bbcef98bc816161986216b85f5bb39621dbadf98b5e81176956f",
            "prop_253642f824ab acce86fa35a230a7602bfdac3659cc55a46f4bcdbbc879495ab3cbcc45ae7486",
        ),
        (
            "prop_c7471590d0ae 1c13d2d579bea898e909668e590227f30307b5e3dee9b48d7394cadc8c517e11",
            "prop_7b6184245977 15512c812adf144f7fad5a824cb54899fb773c4ec6bdf13341ab036d6db549a7",
            "prop_83160be2d2b5 cb697b0fae1be39cd4fc5ef16b601caabfd9788af7456c50078c55747aca6f6c",
            "prop_de97e19ccc98 af2b71f8d141787b1c826a8148dfa8512870877032d17d5115f4317fce8ace4e",
        ),
        (
            "prop_af453acba0f1 3ec169a88f9cc882f8d4fadeee77658d01953f04902a1e1249f2867d090e3bd7",
            "prop_fbdacba2df87 f185e3aaa29fad7b24c128a98ee2e658aa5bb954658bff22c0e7a8ed54819e3e",
            "prop_0356b539da75 d609810bd40e129aaf56811e7efb7471c07a0899ba1184ce5802e7d261d110c2",
        ),
    ),
}
FROZEN_POOLS = {
    name: tuple(tuple(tuple(pair.split(" ", maxsplit=1)) for pair in round_) for round_ in rounds)
    for name, rounds in FROZEN_POOL_LINES.items()
}
FROZEN_ROWS_SHA = {
    "search": "5921639f917e21614beca572c147531f59bd5fbfd185049b79ff44e3ad6470e7",
    "orders": "e639346edb9647ebbff6b8e702f1be37935a052a5b612119de81805023553c19",
}


def reference_recipe(adapter: str, proposer_name: str) -> ResolvedRecipe:
    """Pin source proposal order so an unrelated recipe default cannot alter replay arms."""

    recipe = Recipe(
        "matched-reference",
        1,
        proposer_name,
        Screening(),
        "Frozen full-DEV trajectory for the matched-screening study.",
        operators=REFERENCE_OPERATORS,
    )
    return ResolvedRecipe(recipe, proposer_name, adapter)


def assert_frozen_pool(name: str, round_index: int, candidates: list[Any]) -> None:
    """Reject a replay if proposal identity, harness content, or order has drifted."""

    observed = tuple(
        (candidate.proposal.proposal_id, candidate.harness.sha if candidate.harness else None)
        for candidate in candidates
    )
    try:
        expected = FROZEN_POOLS[name][round_index - 1]
    except IndexError as exc:
        raise ValueError(f"Unexpected frozen {name} round {round_index}") from exc
    if observed != expected:
        raise ValueError(f"Frozen {name} round {round_index} proposal pool drifted")


def assert_frozen_rows(name: str, rows: list[dict[str, Any]]) -> str:
    """Detect drift in every historical cell, not just candidate order."""

    digest = sha256_text(canonical_json(rows))
    if digest != FROZEN_ROWS_SHA[name]:
        raise ValueError(f"Frozen {name} replay rows drifted")
    return digest


def study_summary(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Aggregate logical work without presenting cached fixture calls as API spend."""

    result: dict[str, dict[str, Any]] = {}
    for policy in POLICIES:
        selected = [row for row in rows if row["policy"] == policy]
        reference_wins = [row for row in selected if row["reference"]]
        matched = [row for row in reference_wins if row["winner"] == row["reference"]]
        result[policy] = {
            "rows": len(selected),
            "reference_winners": len(reference_wins),
            "reference_winners_retained": len(matched),
            "winner_recall": round(len(matched) / max(1, len(reference_wins)), 6),
            "eligible_proposals_lost": sum(len(row["eligible_lost"]) for row in selected),
            "extra_no_change": sum(
                row["decision"] == "NO_CHANGE" and bool(row["reference"]) for row in selected
            ),
            "selection_pairs": sum(row["selection_pairs"] for row in selected),
            "dev_pairs": sum(row["dev_pairs"] for row in selected),
            "total_logical_evaluation_pairs": sum(
                row["dev_pairs"] + row["selection_pairs"] for row in selected
            ),
            "selection_task_losses": sum(row["selection_task_losses"] for row in selected),
            "critical_regressions": sum(row["critical_regressions"] for row in selected),
            "decisions": dict(sorted(Counter(row["decision"] for row in selected).items())),
        }
    return result


def compare(name: str, proposer: Any, seeds: range) -> dict[str, Any]:
    dev = load_dataset(name + "-v1", "dev")
    selection = load_dataset(name + "-v1", "selection")
    base = load_harness(Path("tests/fixtures") / f"{name}-agent-v0.1.0")
    frozen_recipe = reference_recipe(base.manifest.adapter, proposer.name)
    reference = evolve(
        base,
        dev,
        selection,
        proposer,
        load_gate(),
        max_rounds=6,
        recipe=frozen_recipe,
    )
    rows = []
    n = len(dev.tasks)
    for index, r in enumerate(reference.rounds, 1):
        pool = [c for c in r.candidates if c.ok]
        assert_frozen_pool(name, index, pool)
        if not 3 <= len(pool) <= 5 or any(v.stage == "screened_out" for v in r.decision.verdicts):
            raise ValueError("Expected the frozen 3–5 candidate full-evaluation fixtures")
        baseline = evaluate(r.champion, dev)
        gains = {}
        for c in pool:
            runs = evaluate(c.harness, dev)
            gains[c.proposal.proposal_id] = {
                a.task.id: int(b.score.success) - int(a.score.success)
                for a, b in zip(baseline, runs, strict=True)
            }

        def replay(pid, keys, gains=gains):
            return sum(gains[pid][k] for k in keys)

        changed = {c.proposal.proposal_id: c.changed_lines for c in pool}
        eligible = {v.proposal_id for v in r.decision.verdicts if v.eligible}
        # Common budget 3N. For staged: 2N + bridge + (pool_size-3)*floor(N/5).
        bridge = n - (len(pool) - 3) * (n // 5)
        for seed in seeds:
            for policy in ("first", "predicted", "random", "staged"):
                config = Screening(
                    "full" if policy == "first" or len(pool) == 3 else policy,
                    2 if policy == "staged" else 3,
                    seed,
                )
                keep, audit = screen(
                    config,
                    pool[:3] if policy == "first" else pool,
                    dev,
                    baseline,
                    replay=replay,
                    bridge_size=bridge,
                )
                if audit["candidate_task_pairs"] != 3 * n:
                    raise RuntimeError("Unequal DEV budgets")
                # Only after the shortlist is frozen, consult full-run SELECTION verdicts.
                verdicts = [v for v in r.decision.verdicts if v.proposal_id in keep]
                d = decide(r.round_id, r.champion.sha, verdicts, changed)
                winner = r.selection_reports.get(d.winner_proposal_id)
                rows.append(
                    dict(
                        round=index,
                        seed=seed,
                        policy=policy,
                        champion=r.champion.sha,
                        pool={c.proposal.proposal_id: c.harness.sha for c in pool},
                        dev_pairs=audit["candidate_task_pairs"],
                        kept=sorted(keep),
                        selection_pairs=sum(v.experiment_id is not None for v in verdicts)
                        * len(selection.tasks),
                        eligible_lost=sorted(eligible - keep),
                        reference=r.decision.winner_sha,
                        winner=d.winner_sha,
                        decision=d.decision,
                        selection_task_losses=winner.losses if winner else 0,
                        critical_regressions=len(winner.critical_regressions) if winner else 0,
                    )
                )
    rows_sha = assert_frozen_rows(name, rows)
    return dict(
        dev=dev.describe(),
        selection=selection.describe(),
        reference_recipe=frozen_recipe.describe(),
        rows=rows,
        rows_sha=rows_sha,
        summary=study_summary(rows),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="new directory for the study and isolated store")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    os.environ["HEL_ARTIFACTS"] = str(args.out.resolve() / "store")
    os.environ["HEL_ROOT"] = str(Path.cwd())
    seeds = range(100)
    manifest: dict[str, Any] = {
        "study": "matched-screening-v2",
        "seeds": list(seeds),
        "policies": list(POLICIES),
        "cost_basis": (
            "logical candidate-task evaluations. Fixture execution has no model calls; "
            "this is not an API-cost estimate."
        ),
        "domains": {},
    }
    for name, proposer in [
        ("search", HeuristicSearchProposer()),
        ("orders", HeuristicOrdersProposer()),
    ]:
        data = compare(name, proposer, seeds)
        write_json(args.out / f"{name}.json", data)
        manifest["domains"][name] = {
            "dev": data["dev"],
            "selection": data["selection"],
            "reference_recipe": data["reference_recipe"],
            "summary": data["summary"],
        }
        for policy, summary in data["summary"].items():
            print(
                name,
                policy,
                summary,
            )
    manifest["manifest_sha"] = sha256_text(canonical_json(manifest))
    write_json(args.out / "summary.json", manifest)


if __name__ == "__main__":
    main()
