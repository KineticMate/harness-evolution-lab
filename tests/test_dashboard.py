"""P5: static dashboard. Generation, link integrity, HTML escaping, sealed isolation."""

from __future__ import annotations

import html
import json
import re
import shutil
from pathlib import Path

import pytest

from hel.adapters.orders.proposer import HeuristicOrdersProposer
from hel.cli import main
from hel.control import release
from hel.control.policy import load_gate
from hel.core.harness import load_harness
from hel.core.types import RunRecord
from hel.core.util import artifact_root, write_json, write_jsonl
from hel.dashboard import build
from hel.evaluation.datasets import load_dataset, public_dir, sealed_dir
from hel.evaluation.runner import evaluate
from hel.evolution.round import evolve
from hel.replay.engine import checkpoint_fork

HOSTILE = "<script>alert('xss')</script>"
ESCAPED = html.escape(HOSTILE, quote=True)


@pytest.fixture(scope="module")
def store(lab: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The shared lab store plus a sealed release, a twin evolution round and a fork."""
    search = load_harness(lab / "harnesses" / "search-agent")
    challenger_dir = tmp_path_factory.mktemp("dash") / "challenger"
    shutil.copytree(search.root, challenger_dir)
    constraints = challenger_dir / "policies" / "constraints.yaml"
    constraints.write_text(
        constraints.read_text().replace('negation_handling: "off"', "negation_handling: filter")
    )
    (sealed_dir("search-v1") / "ledger.jsonl").unlink(missing_ok=True)
    release.request_release(search, load_harness(challenger_dir), "search-v1", load_gate())

    orders = load_harness(lab / "harnesses" / "orders-agent")
    dev, selection = load_dataset("orders-v1", "dev"), load_dataset("orders-v1", "selection")
    evolve(orders, dev, selection, HeuristicOrdersProposer(), load_gate(), max_rounds=1)
    task = next(t for t in dev.tasks if t.category == "cancel_refund")
    run = evaluate(orders, dev, [task])[0].run
    checkpoint_fork(run.run_id, orders, at=1)
    return artifact_root()


@pytest.fixture(scope="module")
def site(store: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("site") / "dashboard"
    build(store, out)
    return out


def _pages(directory: Path) -> dict[str, str]:
    return {
        str(p.relative_to(directory)): p.read_text(encoding="utf-8")
        for p in directory.rglob("*.html")
    }


def test_build_writes_every_view(site: Path):
    pages = _pages(site)
    for name in (
        "index.html",
        "experiments.html",
        "evolution.html",
        "releases.html",
        "registry.html",
        "runs.html",
        "coverage.html",
    ):
        assert name in pages, name
    for prefix in ("exp/", "round/", "run/", "diff/"):
        assert any(p.startswith(prefix) for p in pages), prefix
    assert "WINNER" in pages["evolution.html"] or "NO_CHANGE" in pages["evolution.html"]
    assert "RELEASE_READY" in pages["releases.html"]
    assert "Edges" in pages["coverage.html"] and "orders-v1 / dev" in pages["coverage.html"]


def test_every_relative_link_resolves(site: Path):
    for rel, text in _pages(site).items():
        base = (site / rel).parent
        for target in re.findall(r'href="([^"#]+)', text):
            assert not target.startswith(("http:", "https:", "//")), (rel, target)
            assert (base / html.unescape(target)).resolve().is_file(), (rel, target)


def test_pages_are_self_contained(site: Path):
    for rel, text in _pages(site).items():
        assert "Content-Security-Policy" in text, rel
        assert "default-src &#x27;none&#x27;" in text, rel
        assert not re.search(r"<script[^>]+src=|<link[^>]+stylesheet|@import|url\(", text), rel
        assert text.count("<script") == 1, rel  # the one hashed filter script


def test_experiment_page_reports_the_paired_statistics(site: Path, store: Path):
    report = json.loads(next(store.glob("experiments/*/report.json")).read_text())
    page = (site / "exp" / f"{report['experiment_id']}.html").read_text()
    assert f"{report['n_tasks']} tasks in {report['n_families']} families" in page
    assert "95% CI method" in page and "Gate verdict" in page
    for category in report["per_category"]:
        assert html.escape(category) in page


def test_twin_trace_shows_world_writes_checkpoints_and_fork(site: Path):
    runs = _pages(site / "run")
    with_writes = [t for t in runs.values() if "Writes (" in t and "Writes (0)" not in t]
    assert with_writes and all("Checkpoints (" in t for t in with_writes)
    assert any("Forked from" in t for t in runs.values())
    assert any("tool.call" in t and "list_payments" in t for t in runs.values())


def test_diff_pages_cover_changed_tasks_of_experiments(site: Path, store: Path):
    expected = set()
    for path in store.glob("experiments/*/report.json"):
        report = json.loads(path.read_text())
        if report["dataset"]["split"] == "sealed":
            continue
        for row in report["per_task"]:
            if row["baseline_success"] != row["candidate_success"]:
                expected.add(f"{row['baseline_run']}--{row['candidate_run']}.html")
    assert expected and expected <= {p.name for p in (site / "diff").iterdir()}


def _items(rows: list[dict[str, str]]) -> tuple[set[str], set[str]]:
    return {r["id"] for r in rows}, {r["query"] for r in rows}


def test_no_sealed_task_id_or_query_appears_in_any_generated_file(store: Path, tmp_path: Path):
    out = tmp_path / "all"
    build(store, out, all_runs=True)  # the largest surface: every run and every pair
    sealed_ids: set[str] = set()
    sealed_queries: set[str] = set()
    public_ids: set[str] = set()
    public_queries: set[str] = set()
    base = sealed_dir("_").parent
    for path in base.glob("*/sealed.jsonl"):
        ids, queries = _items([json.loads(line) for line in path.read_text().splitlines()])
        sealed_ids |= ids
        sealed_queries |= queries
    # search-v2 reuses some search-v1 tasks: a string that is public in any dataset's
    # DEV or SELECTION split is not a sealed secret, whichever split of another dataset
    # also holds it.
    for path in Path(public_dir("search-v1")).parent.glob("*/*.jsonl"):
        ids, queries = _items([json.loads(line) for line in path.read_text().splitlines()])
        public_ids |= ids
        public_queries |= queries
    secret_ids = sealed_ids - public_ids
    secret_queries = sealed_queries - public_queries
    assert len(secret_ids) > 100 and len(secret_queries) > 100
    text = "\n".join(p.read_text(encoding="utf-8") for p in out.rglob("*") if p.is_file())
    tokens = set(re.findall(r"[\w.-]+", text))  # whole ids only: a_1 must not match a_10
    tokens |= {t.strip(".-") for t in tokens}
    assert public_ids & tokens  # the scan does find task ids where they are allowed
    assert not secret_ids & tokens
    for query in secret_queries:
        assert query not in text and html.escape(query) not in text, query
    assert "holdout" in (out / "releases.html").read_text()


def _hostile_store(root: Path) -> None:
    run = RunRecord.model_validate(
        {
            "run_id": "run_0123456789ab",
            "trace_id": "tr_000000000000",
            "task_id": "task_x",
            "harness_sha": "a" * 64,
            "fixture_sha": "b" * 64,
            "mode": "fresh",
            "status": "error",
            "error": HOSTILE,
            "output": {"results": [HOSTILE], "metadata": {"reply": HOSTILE}},
            "world": {
                "final_state": {"orders": {"1": {"note": HOSTILE}}},
                "events": [
                    {
                        "seq": 1,
                        "operation": "cancel_order",
                        "table": "orders",
                        "id": "1",
                        "before": {"note": "x"},
                        "after": {"note": HOSTILE},
                    }
                ],
            },
        }
    )
    directory = root / "runs" / run.run_id
    write_json(directory / "run.json", run.model_dump())
    span = {
        "trace_id": run.trace_id,
        "run_id": run.run_id,
        "task_id": run.task_id,
        "harness_sha": run.harness_sha,
        "duration_ms": 0.0,
        "cost_units": 0.0,
    }
    write_jsonl(
        directory / "spans.jsonl",
        [
            {**span, "span_id": "sp_001", "parent_span_id": None, "seq": 1,
             "operation": "agent.run", "input": {"query": HOSTILE}, "output": HOSTILE},
            {**span, "span_id": "sp_002", "parent_span_id": "sp_001", "seq": 2,
             "operation": "tool.call", "tool_name": "<img src=x onerror=alert(1)>",
             "input": {"args": {"q": HOSTILE}}, "output": {"text": HOSTILE},
             "error_type": HOSTILE},
        ],
    )  # fmt: skip
    write_json(
        directory / "world.json",
        {
            "initial": {"orders": {"1": {"note": "x"}}},
            "checkpoints": [{"seq": 1, "events": 1, "state": {"orders": {"1": {"note": HOSTILE}}}}],
            "final": {"orders": {"1": {"note": HOSTILE}}},
            "events": run.world.model_dump()["events"] if run.world else [],
        },
    )
    (root / "registry.jsonl").write_text(
        json.dumps({"at": "now", "harness_sha": "a" * 64, "status": "REJECTED", "why": HOSTILE})
        + "\n"
    )


def test_untrusted_span_text_is_rendered_inert(tmp_path: Path):
    root = tmp_path / "artifacts"
    _hostile_store(root)
    out = tmp_path / "site"
    build(root, out)
    page = (out / "run" / "run_0123456789ab.html").read_text()
    assert ESCAPED in page
    assert html.escape("<img src=x onerror=alert(1)>") in page
    for text in _pages(out).values():
        assert HOSTILE not in text
        assert "<img" not in text
        assert text.count("<script") == 1


def test_sealed_rows_are_dropped_even_if_a_record_carries_them(store: Path, tmp_path: Path):
    root = tmp_path / "artifacts"
    secret = "sealed_secret_task_42"
    report = json.loads(next(store.glob("experiments/*/report.json")).read_text())
    leaked = {
        **report,
        "experiment_id": "exp_00000000dead",
        "dataset": {**report["dataset"], "split": "sealed"},
        "per_task": [{**report["per_task"][0], "task_id": secret}],
    }
    write_json(root / "experiments" / "exp_00000000dead" / "report.json", leaked)
    write_json(
        root / "releases" / "rel_00000000beef" / "release.json",
        {
            "release_id": "rel_00000000beef",
            "dataset_id": "search-v1",
            "baseline_sha": "a" * 64,
            "candidate_sha": "b" * 64,
            "holdout": {**leaked, "critical_regressions": [secret]},
            "passed": False,
            "reasons": [],
            "queries_used": 1,
            "queries_budget": 5,
            "status": "REJECTED_HOLDOUT",
        },
    )
    write_json(
        root / "releases" / "rel_00000000beef" / "shadow" / "shd_000000000001.json",
        {"shadow_id": "shd_000000000001", "verdict": "FAIL", "n_requests": 40,
         "breaches": ["cost 1.30x exceeds cap"], "requests": [{"id": secret}]},
    )  # fmt: skip
    out = tmp_path / "site"
    build(root, out)
    assert not (out / "exp" / "exp_00000000dead.html").exists()
    assert "cost 1.30x exceeds cap" in (out / "releases.html").read_text()
    assert "rel_00000000beef" in (out / "releases.html").read_text()
    for text in _pages(out).values():
        assert secret not in text


def test_the_build_executes_no_agent(store: Path, tmp_path: Path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the dashboard must not execute an agent")

    monkeypatch.setattr("hel.evaluation.runner.execute", forbidden)
    for adapter in (
        "hel.adapters.orders.agent.OrdersAdapter",
        "hel.adapters.search.agent.SearchAdapter",
    ):
        monkeypatch.setattr(f"{adapter}.run", forbidden)
    before = sorted(p.name for p in (store / "runs").iterdir())
    build(store, tmp_path / "site")
    assert sorted(p.name for p in (store / "runs").iterdir()) == before


def test_a_directory_the_build_did_not_create_is_never_replaced(store: Path, tmp_path: Path):
    out = tmp_path / "mine"
    out.mkdir()
    (out / "notes.txt").write_text("keep me")
    with pytest.raises(ValueError, match="not created by"):
        build(store, out)
    assert (out / "notes.txt").read_text() == "keep me"
    target = tmp_path / "site"
    build(store, target)
    build(store, target)  # an earlier build is replaced
    assert (target / "index.html").is_file()


def test_cli_builds_into_the_given_directory(store: Path, tmp_path: Path, capsys):
    assert main(["dashboard", "build", "--out", str(tmp_path / "cli")]) == 0
    assert "Dashboard:" in capsys.readouterr().out
    assert (tmp_path / "cli" / "index.html").is_file()


def test_ids_from_file_contents_never_become_paths(store: Path, tmp_path: Path):
    root = tmp_path / "artifacts"
    report = json.loads(next(store.glob("experiments/*/report.json")).read_text())
    write_json(
        root / "experiments" / "exp_0000000000aa" / "report.json",
        {**report, "experiment_id": "../../../escaped"},
    )
    out = tmp_path / "site"
    result = build(root, out)
    assert not list(tmp_path.parent.rglob("escaped*"))
    assert not list((out / "exp").glob("*")) if (out / "exp").exists() else True
    assert result.problems == ["experiments/exp_0000000000aa: ValueError"]
