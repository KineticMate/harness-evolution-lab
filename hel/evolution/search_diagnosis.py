"""DEV-only, trace-derived diagnosis for ranked search.

The functions here use only IDs exposed by search calls and final output IDs.
They neither inspect query text nor recommend a particular policy edit.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from hel.core.types import Task

MissingStage = Literal["pool", "top"]
FamilyClassification = Literal["candidate_starvation", "ranking", "mixed", "no_issue"]


@dataclass(frozen=True)
class GroupDiagnosis:
    """Candidate exposure for one relevant group.

    ``call_coverage`` has one item for each tool call. ``first_missing_stage``
    names the first pipeline stage that lost the group: ``pool`` when no call
    exposed it, ``top`` when a call did but final output did not, or ``None``.
    """

    first_missing_stage: MissingStage | None
    call_coverage: tuple[bool, ...]


@dataclass(frozen=True)
class SearchDiagnosis:
    """A diagnosis for one DEV search request, counted by relevant group."""

    missing_pool: int
    lost_after_pool: int
    covered: int
    groups: tuple[GroupDiagnosis, ...]


@dataclass(frozen=True)
class SearchObservation:
    """Complete, unaggregated DEV evidence for one request."""

    task: Task
    pools: list[list[str]]
    top: list[str]


@dataclass(frozen=True)
class FamilySearchDiagnosis:
    """Support counts from distinct requests in one task family.

    A request supports a failure kind once even when several relevant groups
    have that kind. ``failing_requests`` is the denominator for failure-kind
    support; ``no_issue_support`` records the remaining requests.
    """

    family_id: str
    total_requests: int
    failing_requests: int
    candidate_starvation_support: int
    ranking_support: int
    no_issue_support: int
    classification: FamilyClassification


def _validate_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("invalid identifier")
    return value


def _validate_task(task: Task) -> None:
    if not isinstance(task, Task):
        raise ValueError("invalid DEV task exposure")
    if task.split != "dev":
        raise ValueError("search diagnosis accepts DEV tasks only")
    if not task.id or not task.family_id or not task.relevant_groups:
        raise ValueError("missing DEV task exposure")
    seen_groups: set[tuple[str, ...]] = set()
    for group in task.relevant_groups:
        if not group:
            raise ValueError("missing relevant-group exposure")
        ids = tuple(_validate_id(item) for item in group)
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate identifier in relevant group")
        key = tuple(sorted(ids))
        if key in seen_groups:
            raise ValueError("duplicate relevant-group exposure")
        seen_groups.add(key)


def _validate_observed_ids(
    pools: list[list[str]], top: list[str]
) -> tuple[set[str], tuple[set[str], ...]]:
    if not isinstance(pools, list) or not pools:
        raise ValueError("missing tool-result pools")
    if not isinstance(top, list):
        raise ValueError("invalid final output")
    pool_sets: list[set[str]] = []
    for pool in pools:
        if not isinstance(pool, list):
            raise ValueError("invalid tool-result pool")
        ids = [_validate_id(item) for item in pool]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate identifier in tool-result pool")
        pool_sets.append(set(ids))
    top_ids = [_validate_id(item) for item in top]
    if len(top_ids) != len(set(top_ids)):
        raise ValueError("duplicate final identifier")
    exposed = set().union(*pool_sets)
    if not set(top_ids).issubset(exposed):
        raise ValueError("final output is not a subset of tool-result pools")
    return set(top_ids), tuple(pool_sets)


def diagnose_search(task: Task, pools: list[list[str]], top: list[str]) -> SearchDiagnosis:
    """Locate failures before candidate exposure or after it."""

    _validate_task(task)
    top_ids, pool_sets = _validate_observed_ids(pools, top)
    missing_pool = lost_after_pool = covered = 0
    groups: list[GroupDiagnosis] = []
    for group in task.relevant_groups:
        relevant = set(group)
        coverage = tuple(bool(relevant & pool) for pool in pool_sets)
        if relevant & top_ids:
            covered += 1
            missing_stage: MissingStage | None = None
        elif any(coverage):
            lost_after_pool += 1
            missing_stage = "top"
        else:
            missing_pool += 1
            missing_stage = "pool"
        groups.append(GroupDiagnosis(missing_stage, coverage))
    return SearchDiagnosis(missing_pool, lost_after_pool, covered, tuple(groups))


def aggregate_search_diagnoses(
    observations: Sequence[SearchObservation],
) -> dict[str, FamilySearchDiagnosis]:
    """Aggregate complete DEV observations without converting them into edits."""

    if not observations:
        raise ValueError("missing search observations")
    by_family: dict[str, list[SearchDiagnosis]] = {}
    seen_requests: set[str] = set()
    for observation in observations:
        if not isinstance(observation, SearchObservation):
            raise ValueError("invalid search observation")
        if observation.task.id in seen_requests:
            raise ValueError("duplicate search observation")
        seen_requests.add(observation.task.id)
        diagnosis = diagnose_search(observation.task, observation.pools, observation.top)
        by_family.setdefault(observation.task.family_id, []).append(diagnosis)

    result: dict[str, FamilySearchDiagnosis] = {}
    for family_id, diagnoses in by_family.items():
        starvation = sum(diagnosis.missing_pool > 0 for diagnosis in diagnoses)
        ranking = sum(diagnosis.lost_after_pool > 0 for diagnosis in diagnoses)
        no_issue = sum(
            diagnosis.missing_pool == 0 and diagnosis.lost_after_pool == 0
            for diagnosis in diagnoses
        )
        failing = len(diagnoses) - no_issue
        if failing == 0:
            classification: FamilyClassification = "no_issue"
        elif starvation and ranking:
            classification = "mixed"
        elif starvation:
            classification = "candidate_starvation"
        else:
            classification = "ranking"
        result[family_id] = FamilySearchDiagnosis(
            family_id=family_id,
            total_requests=len(diagnoses),
            failing_requests=failing,
            candidate_starvation_support=starvation,
            ranking_support=ranking,
            no_issue_support=no_issue,
            classification=classification,
        )
    return result
