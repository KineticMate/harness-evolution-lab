"""Failure Analyzer: classify failed DEV runs, cluster them, build an Evidence Pack.

The pack is the *only* thing a proposer learns about behaviour. It is built from
the DEV split exclusively and contains representative examples, not raw traces.
Text inside it (queries, titles) is untrusted data, never instructions.
"""

from __future__ import annotations

from collections import defaultdict

from hel.core.adapter import AgentAdapter
from hel.core.harness import Harness
from hel.core.types import EvidencePack, Failure, FailureCluster, ScoredRun
from hel.core.util import short_id
from hel.evaluation.datasets import Dataset
from hel.evaluation.runner import load_spans, summarize

MAX_EXAMPLES = 6
_SEVERITY_ORDER = ["low", "medium", "high", "critical"]


def analyze(
    harness: Harness, dataset: Dataset, scored: list[ScoredRun], adapter: AgentAdapter
) -> tuple[list[Failure], EvidencePack]:
    if dataset.split != "dev":
        raise PermissionError("evidence may only be built from the DEV split")
    failures: list[Failure] = []
    for item in scored:
        failure = adapter.diagnose(item, load_spans(item.run.run_id), dataset.fixture_dir)
        if failure is not None:
            failures.append(failure)

    grouped: dict[str, list[Failure]] = defaultdict(list)
    for failure in failures:
        grouped[failure.category].append(failure)
    hints = adapter.artifact_hints()
    clusters: list[FailureCluster] = []
    for category, items in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        # one example per family first, so the sample is not a pile of paraphrases
        representative: list[Failure] = []
        seen: set[str] = set()
        for failure in items:
            if failure.family_id not in seen:
                seen.add(failure.family_id)
                representative.append(failure)
        examples = (representative + [f for f in items if f not in representative])[:MAX_EXAMPLES]
        clusters.append(
            FailureCluster(
                cluster_id=short_id("fc", harness.sha, category, n=8),
                category=category,
                count=len(items),
                sample_size=len(scored),
                severity=max((f.severity for f in items), key=_SEVERITY_ORDER.index),
                trace_ids=[f.trace_id for f in examples],
                observed_pattern=items[0].summary,
                linked_artifacts=hints.get(category, []),
                examples=[{"trace_id": f.trace_id, **f.evidence} for f in examples],
            )
        )
    manifest = harness.manifest
    pack = EvidencePack(
        harness_sha=harness.sha,
        dataset=dataset.describe(),
        baseline_metrics=summarize(scored),
        clusters=clusters,
        constraints={
            "allowed_mutations": manifest.allowed_mutations,
            "max_changed_files": manifest.max_changed_files,
            "max_patch_lines": manifest.max_patch_lines,
        },
    )
    return failures, pack
