"""Small regressions independent of the fresh evaluation cases."""

import pytest
import yaml

from hel.adapters.search.agent import refine_results
from hel.adapters.search.policies import REWRITE, SpanRule
from hel.evolution.group_retrieval import group_proposals, prune_regressions
from hel.evolution.retrieval_induction import propose_retrieval
from scripts.product_worker import transfer_slate
from tests.test_retrieval_induction import _row, _trace


def test_protects_positive_variant_and_preserves_order_on_shared_word():
    rule = SpanRule(
        markers=["except"], width=4, phase="results", protect_shared=True, protect_intent="best"
    )
    items = [
        dict(title=t)
        for t in ["copper frame 12mm", "steel frame 35mm", "copper frame 35mm", "bronze sheet"]
    ]
    result = refine_results(items, "35mm copper", ["frame", "steel"], ["title"], rule)
    assert result == items[2:]
    assert refine_results(items, "unknown", ["frame", "sheet"], ["title"], rule) == items
    old = rule.model_copy(update={"protect_intent": "off"})
    assert refine_results(items, "35mm copper", ["frame", "steel"], ["title"], old) == items[-1:]


def test_balanced_retrieval_rejects_misaligned_trace_and_prunes_bad_trigger(harness):
    rows = [
        _row(harness, "a", "one", "zircon", "target"),
        _row(harness, "b", "one", "ruby", "target"),
    ]
    trace = {r.task.id: _trace(r, r.task.query) for r in rows}
    catalog = [dict(id="target", title="synthetic cord"), dict(id="other", title="generic box")]
    terms, ps = group_proposals(harness, rows, trace, catalog, {"a", "b"}, {})
    assert set(terms) == {"zircon", "ruby"} and ps
    before = rows[0].model_copy(deep=True)
    before.run.output.results[:] = ["target"]
    trace["a"][0] = trace["a"][0].model_copy(update={"input": {"tokens": ["zircon"]}})
    removed, retry = prune_regressions(harness, ps[0], [before], [rows[0]], trace)
    assert removed == ["zircon"] and retry
    policy = yaml.safe_load(retry.edits[REWRITE])["expansions"]
    assert "ruby" in policy and "zircon" not in policy
    assert group_proposals(harness, rows, trace, catalog, set(), {}) == ({}, [])
    trace["b"][1] = trace["b"][1].model_copy(update={"task_id": "wrong"})
    with pytest.raises(ValueError, match="aligned offline"):
        propose_retrieval(harness, rows, trace, catalog)


def test_same_retrieval_slot_in_g2_only():
    native = ["weight", "mined-expansions", "another"]
    legal = [*native, "learned-retrieval"]
    assert transfer_slate(1, native, legal) == native
    assert transfer_slate(2, native, legal) == ["mined-expansions", "learned-retrieval", "weight"]
    assert transfer_slate(3, native, legal) == native
