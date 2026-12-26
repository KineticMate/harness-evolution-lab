"""MCP server: tools driven through the SDK's in-process client.

The deterministic ``search-agent`` and ``orders-agent`` carry the loop. The model-backed
``orders-llm`` adapter is used only to check the spend rules, with the scripted model
from ``hel.adapters.orders_llm.fake``; no test reaches the provider.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import pytest

anyio = pytest.importorskip("anyio")
pytest.importorskip("mcp")

from mcp import Client  # noqa: E402

from hel.adapters.orders_llm.fake import ScriptedSupportModel  # noqa: E402
from hel.core.adapter import get_adapter  # noqa: E402
from hel.core.harness import load_harness  # noqa: E402
from hel.evaluation.datasets import TRUSTED_ENV  # noqa: E402
from hel.mcp import service  # noqa: E402
from hel.mcp.server import build_server  # noqa: E402

SEARCH = "harnesses/search-agent"
ORDERS = "harnesses/orders-agent"
ORDERS_LLM = "harnesses/orders-llm-agent"


def call(name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, Any]:
    """Call one tool in-process. Returns (is_error, structured result or error text)."""

    async def go() -> tuple[bool, Any]:
        async with Client(build_server()) as client:
            result = await client.call_tool(name, arguments or {})
        if result.is_error:
            return True, " ".join(getattr(c, "text", "") for c in result.content)
        return False, result.structured_content

    return anyio.run(go)


def ok(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    is_error, payload = call(name, arguments)
    assert not is_error, payload
    assert isinstance(payload, dict)
    return payload


def refused(name: str, arguments: dict[str, Any]) -> str:
    is_error, payload = call(name, arguments)
    assert is_error, payload
    return str(payload)


@pytest.fixture()
def llm_copy(lab: Path, tmp_path: Path) -> str:
    """A fresh orders-llm harness SHA, so no cached run can stand in for a model call."""
    target = lab / "harnesses" / f"orders-llm-copy-{tmp_path.name}"  # inside the lab root
    shutil.copytree(lab / ORDERS_LLM, target)
    system = target / "prompts" / "system.md"
    system.write_text(system.read_text() + f"\n<!-- {tmp_path.name} -->\n")
    return str(target)


@pytest.fixture()
def scripted_model():
    adapter = get_adapter("orders-llm")
    previous = adapter.model_fn  # type: ignore[attr-defined]
    adapter.model_fn = ScriptedSupportModel()  # type: ignore[attr-defined]
    yield adapter
    adapter.model_fn = previous  # type: ignore[attr-defined]


async def _tool_names() -> set[str]:
    async with Client(build_server()) as client:
        return {t.name for t in (await client.list_tools()).tools}


def test_tool_surface_has_no_release_or_sealed_step() -> None:
    names = anyio.run(_tool_names)
    assert names == {
        "list_harnesses",
        "list_datasets",
        "eval_run",
        "show_run",
        "replay_event",
        "replay_fork",
        "diagnose",
        "compare",
        "evolve",
        "registry_log",
    }
    for word in ("approve", "promote", "release", "rollback", "sealed", "shadow"):
        assert not any(word in n for n in names)


def test_lists_harnesses_and_public_datasets() -> None:
    harnesses = {h["path"]: h for h in ok("list_harnesses")["harnesses"]}
    assert harnesses[SEARCH]["deterministic"] is True
    assert harnesses[SEARCH]["validation_errors"] == []
    assert harnesses[ORDERS_LLM]["deterministic"] is False
    datasets = {d["id"]: d for d in ok("list_datasets")["datasets"]}
    assert {"search-v1", "orders-v1"} <= set(datasets)
    assert set(datasets["search-v1"]["splits"]) == {"dev", "selection"}


def test_sealed_split_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    # The client cannot even name it: the split argument is an enum of public splits.
    refused("eval_run", {"harness": SEARCH, "dataset": "search-v1", "split": "sealed"})
    # And the service refuses it even inside a process that holds the trusted flag.
    monkeypatch.setenv(TRUSTED_ENV, "1")
    with pytest.raises(service.ToolRefused, match="sealed holdout"):
        service.eval_run(SEARCH, "search-v1", "sealed")
    # A path-like dataset id cannot reach another directory.
    text = refused("eval_run", {"harness": SEARCH, "dataset": "../search-v1"})
    assert "unknown dataset" in text


def test_eval_show_and_replay_a_search_run() -> None:
    result = ok("eval_run", {"harness": SEARCH, "dataset": "search-v1", "limit": 20})
    assert result["summary"]["n_tasks"] == 20
    assert result["harness"]["deterministic"] is True
    assert result["spend"] == {"live_model": False}
    assert result["failed"], "the pinned baseline fails some DEV tasks"
    run_id = result["failed"][0]["run_id"]

    shown = ok("show_run", {"run_id": run_id})
    assert shown["run"]["run_id"] == run_id
    assert shown["score"]["success"] is False
    assert shown["spans"]["count"] >= 1
    assert "tool.call" in shown["spans"]["by_operation"]

    replay = ok("replay_event", {"run_id": run_id})
    assert replay["passed"] is True
    assert replay["live_tool_calls"] == 0


def test_bad_run_ids_are_refused() -> None:
    assert "not a run id" in refused("show_run", {"run_id": "../../registry"})
    assert "not found" in refused("show_run", {"run_id": "run_000000000000"})


def test_fork_an_orders_run_from_a_checkpoint() -> None:
    result = ok("eval_run", {"harness": ORDERS, "dataset": "orders-v1", "limit": 10})
    assert result["summary"]["n_tasks"] == 10
    assert result["failed"], "the pinned orders baseline fails some DEV scenarios"
    run_id = result["failed"][0]["run_id"]
    assert ok("show_run", {"run_id": run_id})["replayable"]["fork"] is True

    fork = ok("replay_fork", {"run_id": run_id, "at": 1})
    assert fork["replayed_calls"] == 1
    assert fork["fork"]["mode"] == "checkpoint_fork"
    assert fork["original"]["run_id"] == run_id
    assert fork["score"]["fork"] is not None


def test_diagnose_links_clusters_to_harness_files() -> None:
    result = ok("diagnose", {"harness": SEARCH, "dataset": "search-v1"})
    assert result["dataset"]["split"] == "dev"
    assert result["clusters"]
    mutable = set(result["constraints"]["allowed_mutations"])
    for cluster in result["clusters"]:
        assert cluster["count"] >= 1
        assert len(cluster["examples"]) <= 3
        assert set(cluster["linked_artifacts"]) <= mutable | {"harness.yaml"}
    assert any(c["linked_artifacts"] for c in result["clusters"])


def test_compare_a_harness_with_itself_changes_nothing() -> None:
    result = ok("compare", {"baseline": SEARCH, "candidate": SEARCH, "dataset": "search-v1"})
    assert result["dataset"]["split"] == "selection"
    assert result["delta_pp"] == 0
    assert result["hard_failures"] == result["baseline_hard_failures"] == 0
    assert result["decision"] != "ELIGIBLE_FOR_RELEASE_CHECK"
    assert result["reasons"]
    assert result["report"].endswith("report.md")


def test_evolve_never_touches_the_harness_directory(lab: Path) -> None:
    before = load_harness(lab / SEARCH).sha
    result = ok("evolve", {"harness": SEARCH, "dataset": "search-v1", "rounds": 1, "candidates": 2})
    assert result["decision"] in {"CANDIDATE_FOUND", "NO_CHANGE"}
    assert result["start_sha"] == before
    assert load_harness(lab / SEARCH).sha == before
    if result["decision"] == "CANDIDATE_FOUND":
        assert "hel release check" in result["next_step"]

    log = ok("registry_log", {"limit": 5})
    assert log["total"] >= 1  # the round recorded its candidates
    assert 1 <= len(log["events"]) <= 5
    assert "not a SHA prefix" in refused("registry_log", {"harness_sha": "*"})


def test_evolve_refuses_model_backed_adapters() -> None:
    text = refused("evolve", {"harness": ORDERS_LLM, "dataset": "orders-v1"})
    assert "deterministic adapters only" in text


def test_model_backed_runs_need_a_spend_cap(llm_copy: str) -> None:
    # The autouse ``no_provider`` guard would raise on a real model call; the refusal
    # comes first, so nothing is even attempted.
    for tool, extra in (
        ("eval_run", {"limit": 1}),
        ("diagnose", {"limit": 1}),
        ("compare", {"baseline": llm_copy, "candidate": llm_copy}),
    ):
        args = {"harness": llm_copy, "dataset": "orders-v1", **extra}
        if tool == "compare":
            del args["harness"]
        assert "pass max_usd" in refused(tool, args)
    assert "positive" in refused(
        "eval_run", {"harness": llm_copy, "dataset": "orders-v1", "max_usd": 0}
    )


def test_spend_cap_stops_live_model_calls(llm_copy: str, scripted_model: Any) -> None:
    fake = scripted_model.model_fn
    result = ok(
        "eval_run",
        {"harness": llm_copy, "dataset": "orders-v1", "limit": 2, "max_usd": 1e-9},
    )
    spend = result["spend"]
    assert spend["live_model"] is True
    assert spend["cap_reached"] is True
    assert spend["model_calls"] == 0
    assert spend["spent_usd"] == 0
    assert spend["refused_calls"] >= 1
    assert result["warnings"]
    assert result["runs_with_errors"] >= 1
    assert scripted_model.model_fn is fake  # the guard puts the client back


def test_spend_is_metered_under_a_generous_cap(llm_copy: str, scripted_model: Any) -> None:
    result = ok(
        "eval_run",
        {"harness": llm_copy, "dataset": "orders-v1", "limit": 2, "max_usd": 5.0},
    )
    spend = result["spend"]
    assert spend["cap_reached"] is False
    assert 0 < spend["spent_usd"] < 5.0
    assert result["warnings"] == []
    assert result["summary"]["n_tasks"] == 2


def test_unpriced_model_is_refused_before_any_call(llm_copy: str) -> None:
    model_yaml = Path(llm_copy) / "policies" / "model.yaml"
    model_yaml.write_text(
        model_yaml.read_text().replace("claude-haiku-5-5", "claude-unpriced-model")
    )
    calls: list[dict[str, Any]] = []
    adapter = get_adapter("orders-llm")
    previous = adapter.model_fn  # type: ignore[attr-defined]
    fake = ScriptedSupportModel()

    def counting(request: dict[str, Any]) -> dict[str, Any]:
        calls.append(request)
        return fake(request)

    adapter.model_fn = counting  # type: ignore[attr-defined]
    try:
        result = ok(
            "eval_run",
            {"harness": llm_copy, "dataset": "orders-v1", "limit": 2, "max_usd": 1e-9},
        )
    finally:
        adapter.model_fn = previous  # type: ignore[attr-defined]
    assert calls == []
    assert result["spend"]["unpriced_models"] == ["claude-unpriced-model"]
    assert any("no price" in w for w in result["warnings"])


def test_harness_paths_stay_inside_the_lab_root(lab: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    shutil.copytree(lab / SEARCH, outside)
    (outside / "secret.txt").write_text("not for the store")
    for ref in (str(outside), os.path.relpath(outside, lab)):
        assert "outside the lab root" in refused(
            "eval_run", {"harness": ref, "dataset": "search-v1", "limit": 1}
        )


def test_a_broken_harness_does_not_break_the_listing(lab: Path) -> None:
    broken = lab / "harnesses" / "zz-broken"
    broken.mkdir()
    (broken / "harness.yaml").write_text("adapter: [unclosed\n")
    try:
        rows = ok("list_harnesses")["harnesses"]
        assert any(r["path"].endswith("zz-broken") and "error" in r for r in rows)
        assert "while parsing" in refused(
            "eval_run", {"harness": "harnesses/zz-broken", "dataset": "search-v1"}
        )
    finally:
        shutil.rmtree(broken)


def test_cli_exposes_the_server() -> None:
    from hel.cli import build_parser

    args = build_parser().parse_args(["mcp", "serve"])
    assert args.func.__name__ == "cmd_mcp_serve"


@pytest.fixture()
def tau_copy(lab: Path, tmp_path: Path) -> str:
    """A fresh tau-retail harness SHA inside the lab root."""
    target = lab / "harnesses" / f"tau-retail-copy-{tmp_path.name}"
    shutil.copytree(lab / "harnesses" / "tau-retail-agent", target)
    system = target / "prompts" / "system.md"
    system.write_text(system.read_text() + f"\n<!-- {tmp_path.name} -->\n")
    return str(target)


@pytest.fixture()
def scripted_retail_agent():
    from hel.adapters.tau_retail.fake import ScriptedRetailAgent

    adapter = get_adapter("tau-retail-sdk")
    previous = adapter.agent_fn  # type: ignore[attr-defined]
    adapter.agent_fn = ScriptedRetailAgent()  # type: ignore[attr-defined]
    yield adapter
    adapter.agent_fn = previous  # type: ignore[attr-defined]


def test_agent_sdk_runs_need_a_spend_cap(tau_copy: str) -> None:
    args = {"harness": tau_copy, "dataset": "tau-retail-v1", "limit": 1}
    assert "pass max_usd" in refused("eval_run", args)


def test_agent_sdk_spend_is_capped_per_run(tau_copy: str, scripted_retail_agent: Any) -> None:
    fake = scripted_retail_agent.agent_fn
    args = {"harness": tau_copy, "dataset": "tau-retail-v1", "limit": 8, "max_usd": 0.004}
    spend = ok("eval_run", args)["spend"]
    assert spend["cap_reached"] is True
    assert spend["refused_calls"] >= 1
    # The SDK requires a full per-run reservation before dispatch.
    assert spend["spent_usd"] == 0
    assert spend["model_calls"] == 0
    assert scripted_retail_agent.agent_fn is fake

    generous = ok("eval_run", {**args, "limit": 2, "max_usd": 5.0})
    assert generous["spend"]["cap_reached"] is False
    assert generous["summary"]["success"] == 1.0


def test_evolve_handoff_preserves_the_orders_baseline_and_dataset() -> None:
    result = ok("evolve", {"harness": ORDERS, "dataset": "orders-v1", "rounds": 1})
    assert result["decision"] == "CANDIDATE_FOUND"
    assert f"--baseline {result['start_sha'][:12]} --dataset orders-v1" in result["next_step"]
