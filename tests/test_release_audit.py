"""Regression tests for the hand-off from a release check to a local checkout."""

import shutil

import pytest

from hel.control import release
from hel.control.policy import load_gate
from hel.core.harness import load_harness, snapshot_harness

POLICY = "policies/constraints.yaml"


@pytest.fixture
def pair(tmp_path, harness, variant, monkeypatch):
    # Keep snapshots and reviewer history separate from the rest of the test suite.
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    target = tmp_path / "checkout"
    shutil.copytree(harness.root, target)
    policy = harness.read(POLICY).replace('negation_handling: "off"', "negation_handling: filter")
    return load_harness(target), variant({POLICY: policy})


def test_manual_change_has_no_selection_evidence(pair):
    baseline, candidate = pair
    record = release.request_release(baseline, candidate, "search-v1", load_gate())
    body = (release.release_dir(record.release_id) / "PR_BODY.md").read_text()
    assert "[x] Static validation" in body
    assert "[ ] Paired SELECTION" in body


def test_recheck_keeps_approval_and_rollback_available(pair):
    baseline, candidate = pair
    first = release.request_release(baseline, candidate, "search-v1", load_gate())
    release.approve(first.release_id, "reviewer", baseline.root)
    again = release.request_release(baseline, candidate, "search-v1", load_gate())
    assert again.queries_used == first.queries_used
    assert release.load_release(first.release_id).status == "CHAMPION"
    assert release.rollback(first.release_id, baseline.root, "test").sha == baseline.sha
    with pytest.raises(release.ReleaseError, match="ROLLED_BACK"):
        release.approve(first.release_id, "reviewer", baseline.root)


@pytest.mark.parametrize("stage", ["check", "approve", "rollback"])
def test_changed_snapshot_is_rejected_before_it_can_affect_the_checkout(pair, stage):
    baseline, candidate = pair
    if stage != "check":
        record = release.request_release(baseline, candidate, "search-v1", load_gate())
    if stage == "rollback":
        release.approve(record.release_id, "reviewer", baseline.root)
    before = load_harness(baseline.root).sha
    source = baseline if stage == "rollback" else candidate
    path = snapshot_harness(source) / POLICY
    path.write_text(path.read_text() + "\n# edited after snapshot\n")
    with pytest.raises(release.ReleaseError, match="snapshot"):
        if stage == "check":
            release.request_release(baseline, candidate, "search-v1", load_gate())
        elif stage == "approve":
            release.approve(record.release_id, "reviewer", baseline.root)
        else:
            release.rollback(record.release_id, baseline.root, "test")
    assert load_harness(baseline.root).sha == before


@pytest.mark.parametrize(
    ("edits", "message"),
    [
        ({"extra.txt": "not in the manifest"}, "allowed_mutations"),
        ({POLICY: "invalid: configuration\n"}, "static validation"),
    ],
)
def test_invalid_manual_candidates_never_reach_the_holdout(
    harness, variant, monkeypatch, edits, message
):
    def unexpected_call(*args, **kwargs):
        pytest.fail("invalid candidate reached the holdout")

    monkeypatch.setattr(release.subprocess, "run", unexpected_call)
    with pytest.raises(release.ReleaseError, match=message):
        release.request_release(harness, variant(edits), "search-v1", load_gate())


def test_holdout_from_another_pair_cannot_authorize_this_candidate(pair, monkeypatch):
    import json
    from types import SimpleNamespace

    baseline, candidate = pair
    record = release.request_release(baseline, candidate, "search-v1", load_gate())
    report = record.holdout.model_dump()
    report["candidate_sha"] = baseline.sha
    wrong_pair = json.dumps({"report": report, "queries_used": 1, "queries_budget": 5})
    monkeypatch.setattr(
        release.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=wrong_pair)
    )
    with pytest.raises(release.ReleaseError, match="unexpected holdout report"):
        release.request_release(baseline, candidate, "search-v1", load_gate())


def test_cli_handoff_preserves_the_snapshot_pair_and_dataset(lab, capsys, tmp_path, monkeypatch):
    import shlex

    from hel.cli import main
    from hel.core.harness import resolve_harness

    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    baseline = lab / "harnesses/orders-agent"
    assert (
        main(["evolve", "--rounds", "1", "--harness", str(baseline), "--dataset", "orders-v1"]) == 0
    )
    line = next(s for s in capsys.readouterr().out.splitlines() if s.startswith("Next: "))
    command = shlex.split(line.removeprefix("Next: "))
    assert command[:3] == ["hel", "release", "check"]
    assert command[command.index("--dataset") + 1] == "orders-v1"
    start = resolve_harness(command[command.index("--baseline") + 1])
    end = resolve_harness(command[command.index("--candidate") + 1])
    assert start.sha == load_harness(baseline).sha
    assert release.lineage(start.sha, end.sha, "orders-v1")
    assert not release.lineage(start.sha, end.sha, "search-v1")
