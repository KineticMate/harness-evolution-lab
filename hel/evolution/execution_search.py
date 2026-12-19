"""Generate bounded, data-only execution edits and compare observed DEV outcomes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import product

import yaml

from hel.adapters.search.policies import RETRIEVAL, ExecutionPolicy
from hel.core.harness import Harness
from hel.core.types import PredictedEffect, Proposal
from hel.core.util import short_id
from hel.evolution.search_diagnosis import SearchObservation, diagnose_search


@dataclass(frozen=True)
class Diagnosis:
    families_missing_candidates: int
    families_losing_rank: int
    missing: int
    below_cutoff: int
    covered: int


def diagnosis(rows: Sequence[SearchObservation]) -> Diagnosis:
    missing, lost = set(), set()
    absent = cut = covered = 0
    if not rows or len({r.task.id for r in rows}) != len(rows):
        raise ValueError("need distinct DEV requests")
    for row in rows:
        result = diagnose_search(row.task, row.pools, row.top)
        if result.missing_pool:
            missing.add(row.task.family_id)
        if result.lost_after_pool:
            lost.add(row.task.family_id)
        absent += result.missing_pool
        cut += result.lost_after_pool
        covered += result.covered
    return Diagnosis(len(missing), len(lost), absent, cut, covered)


def execution_edits(
    parent: Harness, evidence: Diagnosis, *, extended: bool = True
) -> dict[str, Proposal]:
    """Open new retrieval plans only on repeated evidence of missing candidates.

    Once active, any one dimension may change, including the number of calls.
    An explicit rollback remains in the menu even after the original symptom clears.
    """
    cfg = parent.yaml(RETRIEVAL)
    current = (
        ExecutionPolicy.model_validate(cfg["execution"]).model_dump()
        if cfg.get("execution")
        else None
    )
    result: dict[str, Proposal] = {}
    if not current and evidence.families_missing_candidates < 2:
        return result

    def offer(name: str, change: dict[str, object]) -> None:
        text = yaml.safe_dump(change, sort_keys=False, default_flow_style=None, width=100)
        result[name] = Proposal(
            proposal_id=short_id("plan", parent.sha, name),
            base_harness_sha=parent.sha,
            mechanism=name,
            hypothesis="Measure the change in completed requests and tool usage",
            evidence_trace_ids=[],
            predicted_effect=PredictedEffect(expected_delta_pp=0, target_failure="retrieval_miss"),
            edits={RETRIEVAL: text},
        )

    if current:
        offer("single-lookup", {k: v for k, v in cfg.items() if k != "execution"})
    splits = ["clauses", "punctuation", "windows"]
    merges = ["score", "rrf", "round_robin"]
    if extended:
        splits.extend(["intent", "catalog"])
        merges.extend(["adaptive", "protected"])
    for split, limit, merge in product(splits, (2, 3, 4), merges):
        if (split == "catalog" or merge == "protected") and limit < 3:
            continue
        if limit > parent.manifest.budgets.max_tool_calls:
            continue
        plan = ExecutionPolicy.model_validate(
            dict(split=split, calls=limit, merge=merge)
        ).model_dump()
        if current and sum(v != current[k] for k, v in plan.items()) != 1:
            continue
        offer(f"{split}-{limit}-{merge}", {**cfg, "execution": plan})
    return result


@dataclass(frozen=True)
class Probe:
    wins: int
    losses: int
    guard_losses: int
    net_groups: int
    win_families: int
    calls: int
    fingerprint: str

    def priority(self) -> tuple[int, ...]:
        # No action name or preferred implementation can buy a higher score.
        return (
            int(self.guard_losses == 0),
            self.wins - self.losses,
            -self.losses,
            self.win_families,
            self.net_groups,
            -self.calls,
        )


def compare(before: Sequence[SearchObservation], after: Sequence[SearchObservation]) -> Probe:
    if not before or len({r.task.id for r in before}) != len(before):
        raise ValueError("invalid DEV pairs")
    wins = losses = guard_losses = groups = calls = 0
    families = set()
    outputs = []
    for a, b in zip(before, after, strict=True):
        if a.task != b.task:
            raise ValueError("misaligned DEV pairs")
        t = a.task
        x, y = (diagnose_search(t, r.pools, r.top).covered for r in (a, b))
        old = x == len(t.relevant_groups) and not set(a.top).intersection(t.forbidden)
        new = y == len(t.relevant_groups) and not set(b.top).intersection(t.forbidden)
        if new and not old:
            wins += 1
            families.add(t.family_id)
        if old and not new:
            losses += 1
            guard_losses += len(t.relevant_groups) == 1
        groups += y - x
        calls += len(b.pools)
        outputs.append((t.id, tuple(b.top)))
    return Probe(
        wins,
        losses,
        guard_losses,
        groups,
        len(families),
        calls,
        short_id("out", str(outputs), n=32),
    )


def shortlist(profiles: Mapping[str, Probe], seed: int, width: int = 3) -> list[str]:
    """Keep distinct observed top fives before repeating equivalent outcomes."""
    if width < 1 or len(profiles) < width:
        raise ValueError("not enough alternatives")
    order = sorted(
        profiles,
        key=lambda k: (profiles[k].priority(), short_id("tie", str(seed), k)),
        reverse=True,
    )
    distinct: list[str] = []
    rest: list[str] = []
    seen = set()
    for name in order:
        fingerprint = profiles[name].fingerprint
        (rest if fingerprint in seen else distinct).append(name)
        seen.add(fingerprint)
    return (distinct + rest)[:width]
