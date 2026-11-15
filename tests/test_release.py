"""P4: sealed holdout isolation, query budget, approval and rollback."""

from __future__ import annotations

import json

import pytest

from hel.control import release
from hel.control.policy import load_gate
from hel.core.harness import load_harness
from hel.core.util import artifact_root
from hel.evaluation.datasets import sealed_dir
from hel.evolution import registry

CONSTRAINTS = "policies/constraints.yaml"


@pytest.fixture()
def challenger(harness, variant):
    text = harness.read(CONSTRAINTS).replace(
        'negation_handling: "off"', "negation_handling: filter"
    )
    return variant({CONSTRAINTS: text})


@pytest.fixture()
def record(harness, challenger):
    return release.request_release(harness, challenger, "search-v1", load_gate())


def test_sealed_check_runs_in_a_trusted_process_and_returns_aggregates_only(record):
    assert record.passed and record.status == "RELEASE_READY"
    assert record.holdout.dataset["split"] == "sealed"
    assert record.holdout.per_task == [] and record.holdout.n_tasks > 0
    directory = release.release_dir(record.release_id)
    sealed_ids = {
        json.loads(line)["id"]
        for line in (sealed_dir("search-v1") / "sealed.jsonl").read_text().splitlines()
    }
    sealed_queries = {
        json.loads(line)["query"]
        for line in (sealed_dir("search-v1") / "sealed.jsonl").read_text().splitlines()
    }
    public_text = "".join(p.read_text() for p in directory.iterdir())
    assert not any(task_id in public_text for task_id in sealed_ids)
    assert not any(query in public_text for query in sealed_queries)


def test_sealed_traces_never_reach_the_shared_artifact_store(record):
    sealed_queries = [
        json.loads(line)["query"]
        for line in (sealed_dir("search-v1") / "sealed.jsonl").read_text().splitlines()
    ]
    shared = "".join(p.read_text() for p in artifact_root().glob("runs/*/capsule.json"))
    assert not any(f'"{query}"' in shared for query in sealed_queries)
    assert list((sealed_dir("search-v1") / "private-artifacts" / "runs").iterdir())


def test_pr_body_links_failure_to_decision(record):
    body = (release.release_dir(record.release_id) / "PR_BODY.md").read_text()
    for needle in ("Sealed holdout", "95% CI", "- [ ] Human approval", "Rollback", "```diff"):
        assert needle in body


def test_repeating_a_check_is_free_but_new_candidates_consume_the_budget(harness, variant, record):
    again = release.request_release(
        harness,
        load_harness(artifact_root() / "harnesses" / record.candidate_sha),
        "search-v1",
        load_gate(),
    )
    assert again.queries_used == record.queries_used
    budget = record.queries_budget
    with pytest.raises(release.ReleaseError, match="exhausted"):
        for n in range(budget + 1):
            probe = variant({"policies/fallback.yaml": f"enabled: false\nmin_results: {n}\n"})
            release.request_release(harness, probe, "search-v1", load_gate())


def test_failed_holdout_cannot_be_approved(harness, variant, harness_dir):
    worse = variant(
        {
            "policies/retrieval.yaml": harness.read("policies/retrieval.yaml").replace(
                "top_k: 5", "top_k: 1"
            )
        }
    )
    (sealed_dir("search-v1") / "ledger.jsonl").unlink(missing_ok=True)
    rejected = release.request_release(harness, worse, "search-v1", load_gate())
    assert not rejected.passed and rejected.status == "REJECTED_HOLDOUT"
    with pytest.raises(release.ReleaseError, match="did not pass"):
        release.approve(rejected.release_id, "alice", harness_dir)
    assert load_harness(harness_dir).sha == harness.sha


def test_approve_needs_a_reviewer_then_rollback_restores_the_champion(
    harness, challenger, harness_dir
):
    (sealed_dir("search-v1") / "ledger.jsonl").unlink(missing_ok=True)
    record = release.request_release(harness, challenger, "search-v1", load_gate())
    with pytest.raises(release.ReleaseError, match="reviewer"):
        release.approve(record.release_id, " ", harness_dir)
    promoted = release.approve(record.release_id, "alice", harness_dir)
    assert promoted.sha == challenger.sha == load_harness(harness_dir).sha
    restored = release.rollback(record.release_id, harness_dir, "synthetic critical regression")
    assert restored.sha == harness.sha == load_harness(harness_dir).sha
    statuses = [e["status"] for e in registry.history(challenger.sha)]
    assert statuses[-3:] == ["RELEASE_READY", "CHAMPION", "ROLLED_BACK"]
    assert registry.history(harness.sha)[-1]["status"] == "CHAMPION"


def test_cli_smoke(capsys):
    from hel.cli import main

    assert main(["harness", "validate"]) == 0
    assert main(["eval", "smoke"]) == 0
    assert "Result: PASS" in capsys.readouterr().out
