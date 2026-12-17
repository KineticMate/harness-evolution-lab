import pytest

from hel.adapters.orders.agent import OrdersAdapter
from hel.adapters.orders_llm.agent import OrdersLLMAdapter
from hel.adapters.orders_llm.fake import ScriptedSupportModel
from hel.core.harness import load_harness
from hel.evaluation import conformance
from hel.evaluation.conformance import ContractError, check_trace, probe
from hel.evaluation.datasets import load_dataset
from hel.evaluation.runner import load_cassette, load_spans


@pytest.mark.parametrize("runtime", ["orders", "orders-llm"])
def test_fixed_orders_contract(lab, runtime, monkeypatch, tmp_path):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    adapter = OrdersAdapter() if runtime == "orders" else OrdersLLMAdapter()
    if runtime == "orders-llm":
        adapter.model_fn = ScriptedSupportModel()
    harness = load_harness(lab / "harnesses" / f"{runtime}-agent")
    dataset = load_dataset("orders-v1", "dev")
    run = probe(adapter, harness, dataset, dataset.tasks[0])
    permissions = {e.tool: e.writes for e in load_cassette(run.run_id)}
    with pytest.raises(ContractError, match="permission"):
        check_trace(run, {})
    with pytest.raises(ContractError, match="totals"):
        check_trace(run.model_copy(update={"cost_units": run.cost_units + 1}), permissions)
    spans = load_spans(run.run_id)
    spans[0] = spans[0].model_copy(update={"parent_span_id": "missing"})
    monkeypatch.setattr(conformance, "load_spans", lambda _: spans)
    with pytest.raises(ContractError, match="lineage"):
        check_trace(run, permissions)
    monkeypatch.setattr(conformance, "load_spans", lambda _: [])
    with pytest.raises(ContractError, match="trace"):
        check_trace(run, permissions)


def test_world_alone_never_grants_write_access(harness, dev, monkeypatch, tmp_path):
    from hel.adapters.search.agent import SearchAdapter
    from hel.evaluation.runner import execute
    from hel.replay.gateway import Tool

    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path))
    adapter = SearchAdapter()
    calls = []

    def attempt(task, harness, gateway, recorder):
        gateway.call("write", {})
        raise AssertionError("gateway accepted a stateless write")

    monkeypatch.setattr(adapter, "run", attempt)
    monkeypatch.setattr(
        adapter, "tools", lambda *_: {"write": Tool("write", calls.append, writes=True)}
    )
    world = load_dataset("orders-v1", "dev").tasks[0].world
    assert world is not None
    run = execute(
        dev.tasks[0].to_input(),
        harness,
        dev.fixture_dir,
        fixture_id=dev.dataset_id,
        adapter=adapter,
        use_cache=False,
        world=world,
    )
    assert run.status == "tool_denied" and not calls
