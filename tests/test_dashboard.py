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
from hel.dashboard.site import Site
from hel.dashboard.store import Store
from hel.evaluation.datasets import load_dataset, public_dir, sealed_dir
from hel.evaluation.runner import evaluate
from hel.evolution.round import evolve
from hel.evolution.screening import Screening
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
    evolve(
        orders,
        dev,
        selection,
        HeuristicOrdersProposer(),
        load_gate(),
        max_rounds=1,
        screening=Screening("staged", keep=2, seed=7),
    )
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
        "lineage.html",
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
    failures = f"{report['hard_failures']} (baseline: {report['baseline_hard_failures']})"
    assert f"Hard failures: {failures}." in page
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


def test_round_page_shows_immutable_config_and_screening_audit(site: Path, store: Path):
    rounds = sorted(store.glob("rounds/*/decision.json"))
    assert rounds
    round_id = rounds[-1].parent.name
    text = (site / "round" / f"{round_id}.html").read_text()
    config = json.loads((rounds[-1].parent / "config.json").read_text())
    audit = json.loads((rounds[-1].parent / "screening.json").read_text())
    assert "Experiment configuration" in text
    assert config["config_sha"] in text
    assert "DEV screening audit" in text
    assert str(audit["candidate_task_pairs"]) in text
    for proposal_id in audit["kept"]:
        assert proposal_id in text
    assert "Excluded before full DEV" in text


def test_evolution_rows_link_to_distinct_evolution_sections(site: Path):
    page = (site / "index.html").read_text()
    ids = re.findall(r'href="evolution\.html#(evo_[0-9a-f]+)"', page)
    assert ids
    evolution = (site / "evolution.html").read_text()
    assert all(f'id="{item}"' in evolution for item in ids)


def test_lineage_links_selected_changes_to_evidence_and_quality_cost(site: Path):
    text = (site / "lineage.html").read_text()
    assert "Lineage and decision evidence" in text
    assert "Quality versus cost on SELECTION" in text
    assert "Observed DEV regressions" in text
    assert "round/" in text


def test_release_page_explains_review_shadow_and_rollback_evidence(store: Path, tmp_path: Path):
    root = tmp_path / "artifacts"
    record = json.loads(next(store.glob("releases/*/release.json")).read_text())
    release_id = "rel_00000000face"
    write_json(
        root / "releases" / release_id / "release.json",
        {
            **record,
            "release_id": release_id,
            "status": "ROLLED_BACK",
            "reviewer": "reviewer@example.test",
            "target": "/private/local-target",
        },
    )
    write_json(
        root / "releases" / release_id / "shadow" / "shd_000000000001.json",
        {
            "shadow_id": "shd_000000000001",
            "verdict": "ROLLED_BACK",
            "n_requests": 50,
            "status_counts": {"previous": {"ok": 50}, "champion": {"error": 1}},
            "cost_multiplier": 1.3,
            "p95_latency_multiplier": 1.2,
            "rates_judged": True,
            "breaches": ["cost exceeded"],
        },
    )
    (root / "registry.jsonl").write_text(
        json.dumps(
            {
                "at": "now",
                "harness_sha": record["candidate_sha"],
                "status": "ROLLED_BACK",
                "release_id": release_id,
                "stage": "shadow",
                "verdict": "ROLLED_BACK",
                "shadow_id": "shd_000000000001",
                "reason": "shadow: cost exceeded",
            }
        )
        + "\n"
    )
    out = tmp_path / "site"
    build(root, out)
    text = (out / "releases.html").read_text()
    assert "Review status" in text and "rolled back" in text
    assert "Shadow checks" in text and "Rates judged" in text
    assert "Rollback evidence" in text and "shadow: cost exceeded" in text
    assert "/private/local-target" not in text


def test_legacy_round_without_screening_artifacts_is_explicit(store: Path, tmp_path: Path):
    source = next(store.glob("rounds/*"))
    root = tmp_path / "artifacts"
    target = root / "rounds" / source.name
    shutil.copytree(source, target)
    (target / "config.json").unlink(missing_ok=True)
    (target / "screening.json").unlink(missing_ok=True)
    out = tmp_path / "site"
    build(root, out)
    text = (out / "round" / f"{source.name}.html").read_text()
    assert "older round has no persisted screening audit" in text


def test_dashboard_has_keyboard_and_mobile_affordances(site: Path):
    text = (site / "index.html").read_text()
    assert 'href="#content"' in text
    assert "Skip to content" in text
    assert "focus-visible" in text
    assert "max-width:760px" in text
    assert "event.key === 'Escape'" in text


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


def test_unverified_trace_provenance_is_not_rendered(tmp_path: Path, dev):
    root = tmp_path / "artifacts"
    public = {(task.id, task.query) for task in dev.tasks}
    secret_id, secret_query = "sealed-only-id", "sealed-only query"
    assert (secret_id, secret_query) not in public
    _write_run(
        root,
        "run_0000000000de",
        "a" * 64,
        secret_id,
        secret_query,
        "fresh",
    )
    (root / "runs" / "run_0000000000de" / "spans.jsonl").write_text(
        json.dumps(
            {
                "trace_id": "tr_0000000000de",
                "run_id": "run_0000000000de",
                "task_id": secret_id,
                "span_id": "sp_1",
                "parent_span_id": None,
                "seq": 1,
                "operation": "agent.run",
                "duration_ms": 0,
                "cost_units": 0,
                "input": {"query": secret_query},
                "output": secret_query,
            }
        )
        + "\n"
    )
    out = tmp_path / "site"
    build(root, out, all_runs=True)
    assert not (out / "run" / "run_0000000000de.html").exists()
    text = "\n".join(path.read_text() for path in out.rglob("*.html"))
    assert secret_id not in text and secret_query not in text


def test_nested_symlinks_into_sealed_storage_are_not_read(tmp_path: Path, monkeypatch):
    root = tmp_path / "artifacts"
    sealed = tmp_path / "sealed"
    monkeypatch.setenv("HEL_SEALED_DIR", str(sealed))
    secret = "sealed through a symlink"
    source = sealed / "secret.json"
    write_json(source, {"secret": secret})
    report = root / "experiments" / "exp_0000000000de" / "report.json"
    report.parent.mkdir(parents=True)
    report.symlink_to(source)
    manifest = root / "harnesses" / ("a" * 64) / "harness.yaml"
    manifest.parent.mkdir(parents=True)
    manifest.symlink_to(source)
    out = tmp_path / "site"
    result = build(root, out)
    text = "\n".join(path.read_text() for path in out.rglob("*.html"))
    assert secret not in text
    assert not (out / "exp").exists()
    assert result.problems


def _hostile_store(root: Path, *, task_id: str, query: str) -> None:
    run = RunRecord.model_validate(
        {
            "run_id": "run_0123456789ab",
            "trace_id": "tr_000000000000",
            "task_id": task_id,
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
    write_json(
        directory / "capsule.json",
        {
            "fixture_id": "search-v1",
            "task_input": {"task_id": task_id, "query": query},
        },
    )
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


def test_untrusted_span_text_is_rendered_inert(tmp_path: Path, dev):
    root = tmp_path / "artifacts"
    task = dev.tasks[0]
    _hostile_store(root, task_id=task.id, query=task.query)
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


def _write_run(
    root: Path, run_id: str, harness_sha: str, task_id: str, query: str, mode: str
) -> None:
    run = RunRecord(
        run_id=run_id,
        trace_id=f"tr_{run_id[4:]}",
        task_id=task_id,
        harness_sha=harness_sha,
        fixture_sha="f" * 64,
        mode=mode,
        status="ok",
    )
    write_json(root / "runs" / run_id / "run.json", run.model_dump())
    write_json(
        root / "runs" / run_id / "capsule.json",
        {"fixture_id": "search-v1", "task_input": {"task_id": task_id, "query": query}},
    )


def test_repeats_of_experiment_runs_get_no_page_and_are_not_loaded(
    store: Path, tmp_path: Path, dev
):
    root = tmp_path / "artifacts"
    base, cand = "a" * 64, "c" * 64
    task_one, task_two = dev.tasks[:2]
    runs = {
        "run_000001": (base, task_one, "fresh"),  # repeat 0: referenced by experiment
        "run_000002": (cand, task_one, "fresh"),
        "run_000003": (base, task_one, "fresh"),  # repeat 1: same key, not referenced
        "run_000004": (cand, task_one, "fresh"),
        "run_000005": (base, task_one, "checkpoint_fork"),  # fork of experiment run
        "run_000006": (base, task_two, "fresh"),  # single run outside every experiment
    }
    for run_id, (sha, task, mode) in runs.items():
        _write_run(root, run_id, sha, task.id, task.query, mode)
    report = json.loads(next(store.glob("experiments/*/report.json")).read_text())
    row = {
        **report["per_task"][0],
        "task_id": task_one.id,
        "baseline_success": 1.0,
        "candidate_success": 1.0,
        "baseline_run": "run_000001",
        "candidate_run": "run_000002",
    }
    write_json(
        root / "experiments" / "exp_0000000000ab" / "report.json",
        {
            **report,
            "experiment_id": "exp_0000000000ab",
            "dataset": {**report["dataset"], "split": "dev"},
            "baseline_sha": base,
            "candidate_sha": cand,
            "n_runs_per_task": 2,
            "per_task": [row],
        },
    )
    site = Site(Store.load(root))
    site.render()
    assert site.run_pages == {"run_000005", "run_000006"}
    loaded = {run_id for run_id, data in site.store._runs.items() if data is not None}
    assert loaded <= site.run_pages


def test_only_the_latest_champion_of_a_harness_is_shown_as_champion(tmp_path: Path):
    root = tmp_path / "artifacts"
    old, new, other = "1" * 64, "2" * 64, "3" * 64
    for sha, version in ((old, "1.0.0"), (new, "1.1.0")):
        manifest = root / "harnesses" / sha / "harness.yaml"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(f"harness_id: orders-agent\nversion: {version}\n")
    events = [(old, "CHAMPION"), (new, "RELEASE_READY"), (new, "CHAMPION"), (other, "CHAMPION")]
    (root / "registry.jsonl").write_text(
        "".join(
            json.dumps({"at": "now", "harness_sha": s, "status": st}) + "\n" for s, st in events
        )
    )
    build(root, tmp_path / "site")
    index = (tmp_path / "site" / "index.html").read_text()
    assert index.count(">CHAMPION</span>") == 2  # the new orders-agent and the other harness
    assert index.count(">SUPERSEDED</span>") == 1


def test_out_pointing_to_a_file_is_refused(tmp_path: Path):
    out = tmp_path / "site.html"
    out.write_text("keep me")
    with pytest.raises(ValueError, match="not a directory"):
        build(tmp_path / "artifacts", out)
    assert out.read_text() == "keep me"


@pytest.mark.parametrize(
    "case",
    ["release_list", "per_category_list", "success_string", "breaches_int", "registry_sha_list"],
)
def test_unexpected_shapes_are_skipped_as_problems(store: Path, tmp_path: Path, case: str):
    root = tmp_path / "artifacts"
    rel = root / "releases" / "rel_00000000beef"
    record = json.loads(next(store.glob("releases/*/release.json")).read_text())
    record["release_id"] = rel.name
    holdout = record["holdout"]
    if case == "release_list":
        write_json(rel / "release.json", [record])
    elif case == "per_category_list":
        bad = {**holdout, "per_category": list(holdout["per_category"].values())}
        write_json(rel / "release.json", {**record, "holdout": bad})
    elif case == "success_string":
        write_json(
            rel / "release.json", {**record, "holdout": {**holdout, "success_baseline": "x"}}
        )
    else:
        write_json(rel / "release.json", record)
    if case == "breaches_int":
        write_json(
            rel / "shadow" / "shd_000000000001.json",
            {"shadow_id": "shd_000000000001", "verdict": "FAIL", "breaches": 5},
        )
    (root / "registry.jsonl").write_text(
        json.dumps({"at": "now", "harness_sha": "a" * 64, "status": "CHAMPION"})
        + "\n"
        + (
            json.dumps({"at": "now", "harness_sha": ["a" * 64], "status": "CHAMPION"}) + "\n"
            if case == "registry_sha_list"
            else ""
        )
    )
    result = build(root, tmp_path / "site")
    where = {
        "breaches_int": "releases/rel_00000000beef/shadow/shd_000000000001.json",
        "registry_sha_list": "registry.jsonl",
    }.get(case, "releases/rel_00000000beef")
    assert len(result.problems) == 1 and result.problems[0].startswith(where + ":"), result.problems
    releases = (tmp_path / "site" / "releases.html").read_text()
    assert ("rel_00000000beef" in releases) == (case in ("breaches_int", "registry_sha_list"))


def test_repeated_proposal_retains_dev_link_in_both_rounds(store):
    from dataclasses import replace

    snapshot = Store.load(store)
    rnd = next(r for r in snapshot.rounds.values() if r.evidence and r.decision.winner_sha)
    clone_id = "rnd_123456789abc"
    clone = replace(
        rnd, round_id=clone_id, decision=rnd.decision.model_copy(update={"round_id": clone_id})
    )
    snapshot.rounds[clone_id] = clone
    site = Site(snapshot)
    site.plan()
    winner = rnd.decision.winner_proposal_id
    experiment = site.dev_by_proposal[rnd.round_id, winner]
    for key in (rnd.round_id, clone_id):
        assert f"../exp/{experiment}.html" in site.round(key)


def test_counts_ignore_unreadable_run_and_diff(store, monkeypatch):
    snapshot = Store.load(store)
    original = snapshot.run
    missing = next(
        row.candidate_run
        for report in snapshot.experiments.values()
        for row in report.per_task
        if row.baseline_success != row.candidate_success and row.candidate_run in snapshot.run_ids
    )
    monkeypatch.setattr(snapshot, "run", lambda key: None if key == missing else original(key))
    site = Site(snapshot)
    site.render()
    assert missing not in site.run_pages
    for prefix, label in (("run/", "Trace pages"), ("diff/", "Diff pages")):
        total = sum(f.startswith(prefix) for f in site.files)
        assert f"<b>{total}</b><span>{label}</span>" in site.files["index.html"]
    assert not any(missing in pair for pair in site.diff_pairs)
