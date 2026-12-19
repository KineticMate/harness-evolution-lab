"""Reproduce the original missed DEV gain, independently of any challenge labels."""

from unittest.mock import patch

import pytest

from hel.adapters.search.agent import SearchAdapter
from hel.evolution.patcher import Candidate
from hel.evolution.screening import Screening, _profile, screen
from scripts.product_lab import CAP, ProductLab


def test_recover_seed_71_g3_dev_gain(dev, tmp_path):
    # The historical G3 menu came from an independent GEAR trial. Build its
    # parent from scratch through the two deterministic, public G1/G2 edits.
    lab = ProductLab("fixed", 71, dev, tmp_path)
    lab._round(1, "base", ["constraint-filter"])
    lab._round(2, lab.champions[-1], ["mined-expansions"])
    parent = lab.champions[-1]
    assert lab.passes(lab.blocks[parent]) == 103
    candidates = []
    for i, action in enumerate(
        ("generic-cue-routing", "broad-default-routing", "description-weight")
    ):
        pid = f"g3-c{i}"
        proposal = lab.options(parent)[action].model_copy(update={"proposal_id": pid})
        lab.create(3, parent, pid, action)
        candidates.append(Candidate(proposal, lab.harnesses[pid]))
    before = lab.caches[parent].scored

    def profile(pid, ids):
        lab.scores(pid, ids)
        return _profile([lab.caches[pid].scored[i] for i in ids], [before[i] for i in ids])

    def shortlist(mode):
        return screen(
            Screening(mode, keep=1, seed=71),
            candidates,
            dev,
            [before[t.id] for t in dev.tasks],
            replay=profile,
            extra_pairs=18 if mode == "adaptive" else 0,
        )

    old, _ = shortlist("hybrid")
    new, audit = shortlist("adaptive")
    assert old == {"g3-c0"} and new == {"g3-c2"}
    assert audit["stages"][-1]["failed_tasks"] == 14
    assert lab.passes(lab.complete("g3-c0")) == 103
    assert lab.passes(lab.complete("g3-c2")) == 105
    after = lab.caches["g3-c2"].scored
    assert all(not row.score.success or after[k].score.success for k, row in before.items())


def test_lab_refuses_over_budget_scope_before_execution(dev, tmp_path):
    lab = ProductLab("current", 11, dev, tmp_path)
    lab.create(1, lab.base, "c", "constraint-filter")
    lab.executions[0] = CAP - 1
    with patch.object(SearchAdapter, "run") as call, pytest.raises(ValueError, match="budget"):
        lab.scores("c", list(lab.families)[:2])
    call.assert_not_called()
