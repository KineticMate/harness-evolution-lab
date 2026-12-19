from __future__ import annotations

from pathlib import Path

import pytest

from hel.adapters.search.agent import SearchAdapter
from hel.adapters.search.policies import REWRITE
from hel.core.harness import load_harness
from hel.core.types import AgentOutput, RunRecord, Score, ScoredRun, Span, Task
from hel.evolution.retrieval_induction import propose_retrieval


def _row(parent, task_id: str, family: str, query: str, wanted: str) -> ScoredRun:
    task = Task(
        id=task_id,
        family_id=family,
        category="broad",
        split="dev",
        dataset_version="test",
        query=query,
        relevant_groups=[[wanted]],
    )
    run = RunRecord(
        run_id=f"r-{task_id}",
        trace_id=f"t-{task_id}",
        task_id=task_id,
        harness_sha=parent.sha,
        fixture_sha="fixture",
        mode="offline",
        status="ok",
        output=AgentOutput(results=["other"]),
    )
    return ScoredRun(
        task=task,
        run=run,
        score=Score(success=False, recall=0, mrr=0, forbidden_hits=0, hit_groups=0, n_groups=1),
    )


def _trace(row: ScoredRun, source: str) -> list[Span]:
    common = dict(
        trace_id=row.run.trace_id,
        run_id=row.run.run_id,
        task_id=row.task.id,
        harness_sha=row.run.harness_sha,
        parent_span_id=None,
    )
    return [
        Span(
            span_id="rewrite",
            seq=1,
            operation="query.rewrite",
            input={"tokens": [source]},
            output={"terms": [[source, 1.0]], "added": []},
            **common,
        ),
        Span(
            span_id="tool",
            seq=2,
            operation="tool.call",
            input={},
            output={"term_doc_freq": {source: 0}, "results": [{"id": "other"}]},
            **common,
        ),
    ]


def test_induces_catalog_word_only_after_two_family_retrieval_misses(tmp_path: Path):
    root = Path(__file__).parents[1]
    parent = load_harness(root / "harnesses/search-agent")
    rows = [
        _row(parent, "a", "family-a", "opaque custom word", "wanted-a"),
        _row(parent, "b", "family-b", "opaque custom word", "wanted-b"),
    ]
    catalog = [
        {"id": "other", "title": "Other product", "category": "other"},
        {"id": "wanted-a", "title": "Amber packing cushion", "category": "fill"},
        {"id": "wanted-b", "title": "Amber protective cushion", "category": "fill"},
    ]
    diagnosis, proposals = propose_retrieval(
        parent, rows, {row.task.id: _trace(row, "opaque") for row in rows}, catalog
    )
    assert diagnosis["target"] == "retrieval"
    assert diagnosis["mappings"] == [
        {"source": "opaque", "expansions": ["amber", "cushion", "fill"], "families": 2, "tasks": 2}
    ]
    assert len(proposals) == 1
    assert set(proposals[0].edits) == {REWRITE}
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    for path, text in {**parent.files, **proposals[0].edits}.items():
        dest = candidate / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text)
    assert SearchAdapter().validate(load_harness(candidate)) == []


def test_refuses_one_family_or_catalog_known_source():
    root = Path(__file__).parents[1]
    parent = load_harness(root / "harnesses/search-agent")
    row = _row(parent, "a", "same", "opaque", "wanted")
    catalog = [
        {"id": "other", "title": "Other product", "category": "other"},
        {"id": "wanted", "title": "Amber cushion", "category": "fill"},
    ]
    diagnosis, proposals = propose_retrieval(parent, [row], {"a": _trace(row, "opaque")}, catalog)
    assert diagnosis["target"] is None
    assert not proposals


def test_rejects_wrong_harness_and_missing_traces():
    root = Path(__file__).parents[1]
    parent = load_harness(root / "harnesses/search-agent")
    row = _row(parent, "a", "f", "opaque", "wanted")
    with pytest.raises(ValueError, match="one trace"):
        propose_retrieval(parent, [row], {}, [{"id": "wanted", "title": "Amber cushion"}])


def test_accepts_two_distinct_rows_in_one_family_as_repeated_support():
    root = Path(__file__).parents[1]
    parent = load_harness(root / "harnesses/search-agent")
    rows = [
        _row(parent, "a", "same", "opaque first wording", "wanted-a"),
        _row(parent, "b", "same", "opaque second wording", "wanted-b"),
    ]
    catalog = [
        {"id": "other", "title": "Other product", "category": "other"},
        {"id": "wanted-a", "title": "Amber cushion", "category": "fill"},
        {"id": "wanted-b", "title": "Amber padding", "category": "fill"},
    ]
    diagnosis, proposals = propose_retrieval(
        parent, rows, {row.task.id: _trace(row, "opaque") for row in rows}, catalog
    )
    assert diagnosis["target"] == "retrieval"
    assert proposals


def test_refuses_duplicate_wording_in_one_family():
    root = Path(__file__).parents[1]
    parent = load_harness(root / "harnesses/search-agent")
    rows = [
        _row(parent, "a", "same", "opaque wording", "wanted-a"),
        _row(parent, "b", "same", "opaque wording", "wanted-b"),
    ]
    catalog = [
        {"id": "other", "title": "Other product", "category": "other"},
        {"id": "wanted-a", "title": "Amber cushion", "category": "fill"},
        {"id": "wanted-b", "title": "Amber padding", "category": "fill"},
    ]
    diagnosis, proposals = propose_retrieval(
        parent, rows, {row.task.id: _trace(row, "opaque") for row in rows}, catalog
    )
    assert diagnosis["target"] is None
    assert not proposals
