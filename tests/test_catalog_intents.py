"""Mechanism checks independent of WANDS labels and wording."""

import json

import pytest
import yaml

from hel.adapters.search.agent import SearchAdapter
from hel.adapters.search.catalog_intents import infer_parts
from hel.adapters.search.policies import RETRIEVAL
from hel.core.types import TaskInput
from hel.evolution.execution_search import Diagnosis, execution_edits
from hel.observability.recorder import TraceRecorder
from hel.replay.gateway import ToolGateway


def test_separate_products_require_local_support_and_an_unsupported_join():
    docs = {"copper": {1, 2}, "wire": {1, 2}, "ink": {3, 4}, "cartridge": {3, 4}}

    def lookup(token):
        return frozenset(docs.get(token, set()))

    query = "copper wire ink cartridge"
    assert infer_parts(query, 2, lookup) == ["copper wire", "ink cartridge"]
    docs["wire"].add(3)
    assert infer_parts(query, 2, lookup) == [query]
    docs["wire"].remove(3)
    docs["cartridge"].remove(4)
    assert infer_parts(query, 2, lookup) == [query]
    for q in ["copper wire no ink cartridge", "copper wire 2cm ink cartridge", "ink cartridge"]:
        assert infer_parts(q, 3, lookup) == [q]


def test_catalog_path_with_three_unmarked_products_and_replay(tmp_path, variant, harness):
    products = [
        dict(id=f"{i}-{j}", title=title, category="goods", description="", attributes={})
        for i, title in enumerate(["copper wire", "ink cartridge", "rubber duck"])
        for j in range(3)
    ]
    (tmp_path / "catalog.json").write_text(json.dumps(products))
    policy = harness.yaml(RETRIEVAL)
    policy["execution"] = {"split": "catalog", "calls": 4, "merge": "protected"}
    h = variant({RETRIEVAL: yaml.safe_dump(policy)})
    adapter = SearchAdapter()
    task = TaskInput(task_id="arbitrary", query="copper wire ink cartridge rubber duck")

    def run(**kwargs):
        trace = TraceRecorder(trace_id="t", run_id="r", task_id=task.task_id, harness_sha=h.sha)
        gw = ToolGateway(recorder=trace, budgets=h.manifest.budgets, **kwargs)
        output = adapter.run(task, h, gw, trace)
        assert gw.calls == 4
        plan = next(s for s in trace.ordered() if s.operation == "execution.plan")
        assert plan.output["queries"] == ["copper wire", "ink cartridge", "rubber duck"]
        assert len(set(output.results)) == 5 and len(plan.output["original_top"]) == 5
        assert {k.split("-")[0] for k in output.results} == {"0", "1", "2"}
        return gw, output

    gw, actual = run(tools=adapter.tools(tmp_path))
    replay, restored = run(tools={}, mode="replay", cassette=gw.recorded)
    assert replay.live_calls == 0 and restored == actual


@pytest.mark.parametrize("split", ["intent", "catalog"])
def test_splitters_are_earned_and_respect_budget(harness, split):
    assert not execution_edits(harness, Diagnosis(1, 9, 10, 9, 10))
    edits = execution_edits(harness, Diagnosis(3, 0, 3, 0, 0))
    assert f"{split}-4-protected" in edits
    assert f"{split}-2-protected" not in edits
    assert not any(
        name.startswith(split + "-")
        for name in execution_edits(harness, Diagnosis(3, 0, 3, 0, 0), extended=False)
    )
