"""Artifact-lab adapter on a stand-in lab: a tiny CLI and files made in ``tmp_path``.

No real lab, renderer or model is involved. The stand-in CLI
(``tests/fixtures/fake_lab/lab``) follows the contract the adapter documents.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from hel.adapters.artifact_lab import dataset as lab_dataset
from hel.adapters.artifact_lab import lab
from hel.adapters.artifact_lab.agent import ArtifactLabAdapter
from hel.cli import main as cli
from hel.core.harness import Harness, load_harness
from hel.evaluation.compare import compare_paired
from hel.evaluation.datasets import DatasetError, load_dataset, write_dataset
from hel.evaluation.runner import evaluate, execute, load_cassette, summarize
from hel.evaluation.scorers import score_run

FAKE_CLI = Path(__file__).parent / "fixtures" / "fake_lab" / "lab"
TASKS = {"tea-card": ["front", "back"], "tea-menu": ["inside"], "bike-card": ["front", "back"]}


def make_task(root: Path, name: str, sides: list[str]) -> None:
    directory = root / "tasks" / name
    directory.mkdir(parents=True)
    (directory / "picture.txt").write_text(f"picture of {name}\n")
    (directory / "task.json").write_text(
        json.dumps(
            {"id": name, "product": name.split("-")[1], "picture": "picture.txt", "sides": sides}
        )  # fmt: skip
    )


def make_result(
    root: Path, name: str, task: str, svgs: dict[str, str], usd: float, minutes: float = 5.0
) -> None:
    directory = root / "results" / name
    (directory / "source" / "assets").mkdir(parents=True)
    (directory / "source" / "assets" / "photo.txt").write_text("asset\n")
    for side, body in svgs.items():
        (directory / "source" / f"{side}.svg").write_text(body)
    (directory / "run.json").write_text(json.dumps({"task": task}))
    (directory / "agents.json").write_text(
        json.dumps(
            [
                {
                    "role": "builder",
                    "model": "stand-in",
                    "usd": usd,
                    "replies": 20,
                    "minutes": minutes,
                }
            ]
        )  # fmt: skip
    )
    (directory / "spend.json").write_text(json.dumps([{"tool": "asset", "usd": 0.01}]))


GOOD = "picture of {task}\ntext ok\ntext ok\n"


def write_harness(root: Path, name: str, results: dict[str, str]) -> Harness:
    directory = root / name
    (directory / "policies").mkdir(parents=True)
    (directory / "harness.yaml").write_text(
        yaml.safe_dump(
            {
                "harness_id": name,
                "version": "0.1.0",
                "adapter": "artifact-lab",
                "allowed_mutations": ["policies/builder.yaml"],
                "budgets": {"max_tool_calls": 2, "max_cost_units": 5.0},
                "scoring_profile": "artifact_gates_v1",
            }  # fmt: skip
        )
    )
    (directory / "policies" / "builder.yaml").write_text(
        yaml.safe_dump({"kind": "recorded", "results": results})
    )
    return load_harness(directory)


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A lab, a HEL root with a dataset built from it, and two harnesses."""
    lab_dir, root = tmp_path / "lab", tmp_path / "root"
    lab_dir.mkdir()
    shutil.copy(FAKE_CLI, lab_dir / "lab")
    for name, sides in TASKS.items():
        make_task(lab_dir, name, sides)
        body = GOOD.format(task=name)
        make_result(lab_dir, f"{name}-slow", name, {s: body for s in sides}, usd=2.0, minutes=20)
        make_result(lab_dir, f"{name}-fast", name, {s: body for s in sides}, usd=0.5, minutes=5)
    monkeypatch.setenv(lab.LAB_ENV, str(lab_dir))
    monkeypatch.setenv("HEL_ROOT", str(root))
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("HEL_SEALED_DIR", str(tmp_path / "sealed"))
    spec = tmp_path / "split.yaml"
    spec.write_text(
        yaml.safe_dump(
            {
                "dataset_id": "lab-test",
                "version": "1",
                "cli": "lab",
                "splits": {
                    "dev": [
                        {"task": "tea-card", "family": "tea"},
                        {"task": "tea-menu", "family": "tea"},
                    ],
                    "selection": [{"task": "bike-card"}],
                    "sealed": [],
                },
            }  # fmt: skip
        )
    )
    assert cli(["dataset", "lab", "--spec", str(spec)]) == 0
    return tmp_path


def harness(world: Path, name: str, suffix: str) -> Harness:
    return write_harness(world / "root", name, {t: f"{t}-{suffix}" for t in TASKS})


def test_dataset_carries_sides_and_task_hashes(world: Path) -> None:
    dev = load_dataset("lab-test", "dev")
    assert [t.id for t in dev.tasks] == ["tea-card", "tea-menu"]
    card = dev.tasks[0]
    assert card.artifact is not None and card.artifact.sides == ["front", "back"]
    assert (card.family_id, card.category) == ("tea", "card")
    catalog = json.loads((dev.fixture_dir / "catalog.json").read_text())
    assert catalog["tasks"]["tea-card"]["sha"] == lab.task_sha(world / "lab", "tasks/tea-card")


def test_recorded_build_is_scored_and_costed(world: Path) -> None:
    scored = evaluate(harness(world, "slow", "slow"), load_dataset("lab-test", "dev"))
    assert [s.score.success for s in scored] == [True, True]
    card = scored[0]
    assert card.run.cost_units == pytest.approx(2.01)  # agents 2.00 + assets 0.01
    assert card.run.latency_ms == pytest.approx(20 * 60_000)
    assert card.score.recall == 1.0 and card.score.n_groups == 2
    assert card.run.output is not None
    assert card.run.output.metadata["build"]["result"] == "tea-card-slow"
    assert summarize(scored)["mean_cost_units"] == pytest.approx(2.01)
    assert [e.tool for e in load_cassette(card.run.run_id)] == ["builder", "measure"]


def test_failed_gate_and_missing_side_fail_the_task(world: Path) -> None:
    lab_dir = world / "lab"
    bad_back = "text ok\ntext bad\nFAIL_GATE:fonts\n"
    make_result(lab_dir, "tea-card-gate", "tea-card",
                {"front": GOOD.format(task="tea-card"), "back": bad_back}, usd=1.0)  # fmt: skip
    make_result(lab_dir, "tea-menu-empty", "tea-menu", {}, usd=1.0)
    h = write_harness(world / "root", "broken",
                      {"tea-card": "tea-card-gate", "tea-menu": "tea-menu-empty"})  # fmt: skip
    card, menu = evaluate(h, load_dataset("lab-test", "dev"))
    assert not card.score.success and card.score.failed_checks == ["back: gate fonts"]
    assert card.score.recall == pytest.approx(3 / 4)
    assert not menu.score.success and menu.score.failed_checks == ["inside: not delivered"]
    adapter = ArtifactLabAdapter()
    assert adapter.diagnose(card, [], Path()).category == "gate_failed"  # type: ignore[union-attr]
    assert adapter.diagnose(menu, [], Path()).category == "side_missing"  # type: ignore[union-attr]


def test_paired_comparison_reports_the_cost_ratio(world: Path) -> None:
    report = compare_paired(
        harness(world, "slow", "slow"), harness(world, "fast", "fast"),
        load_dataset("lab-test", "dev"),
    )  # fmt: skip
    assert (report.success_baseline, report.success_candidate) == (1.0, 1.0)
    assert report.delta_pp == 0.0
    assert report.cost_multiplier == pytest.approx(0.51 / 2.01, abs=1e-3)


def test_replay_serves_the_measurement_without_the_lab(
    world: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h, dataset = harness(world, "slow", "slow"), load_dataset("lab-test", "dev")
    task = dataset.tasks[0]
    fresh = execute(task.to_input(), h, dataset.fixture_dir, fixture_id="lab-test")
    monkeypatch.delenv(lab.LAB_ENV)  # a replay must not need the lab at all
    replayed = execute(
        task.to_input(), h, dataset.fixture_dir, fixture_id="lab-test",
        mode="event_playback", cassette=load_cassette(fresh.run_id),
    )  # fmt: skip
    assert replayed.live_tool_calls == 0
    assert replayed.output == fresh.output
    assert score_run(task, replayed).success


def test_changed_task_and_foreign_build_are_refused(world: Path) -> None:
    dataset = load_dataset("lab-test", "dev")
    wrong = write_harness(world / "root", "wrong", {"tea-card": "tea-menu-slow"})
    card = evaluate(wrong, dataset, dataset.tasks[:1])[0]
    assert card.run.status == "error" and "not of this task" in (card.run.error or "")
    assert not card.score.success

    (world / "lab" / "tasks" / "tea-card" / "picture.txt").write_text("another picture\n")
    changed = evaluate(harness(world, "slow2", "slow"), dataset, dataset.tasks[:1])[0]
    assert changed.run.status == "error" and "changed in the lab" in (changed.run.error or "")


def test_a_build_cannot_replace_the_picture_or_leave_the_lab(world: Path) -> None:
    lab_dir = world / "lab"
    make_result(lab_dir, "tea-menu-cheat", "tea-menu", {"inside": "nothing like it\ntext ok\n"},
                usd=0.1)  # fmt: skip
    cheat = lab_dir / "results" / "tea-menu-cheat" / "source" / "picture"
    cheat.mkdir()
    (cheat / "picture.txt").write_text("nothing like it\n")  # would make the check agree
    measured = lab.measure(lab_dir, "lab", "tasks/tea-menu",
                           "results/tea-menu-cheat/source", ["inside"])  # fmt: skip
    assert measured["inside"]["ssim"] == 0.5  # compared with the task's own picture
    with pytest.raises(lab.LabError, match="leaves the lab"):
        lab.measure(lab_dir, "lab", "tasks/tea-menu", "../outside", ["inside"])


def test_harness_validation_and_split_file_errors(world: Path, tmp_path: Path) -> None:
    adapter = ArtifactLabAdapter()
    assert adapter.validate(harness(world, "ok", "slow")) == []
    bad = write_harness(world / "root", "bad", {})
    (bad.root / "policies" / "builder.yaml").write_text("kind: live\n")
    assert "builder.yaml" in adapter.validate(load_harness(bad.root))[0]

    twice = tmp_path / "twice.yaml"
    twice.write_text(
        yaml.safe_dump(
            {
                "dataset_id": "x",
                "version": "1",
                "cli": "lab",
                "splits": {"dev": [{"task": "tea-card"}], "selection": [{"task": "tea-card"}]},
            }
        )  # fmt: skip
    )
    with pytest.raises(DatasetError, match="listed twice"):
        lab_dataset.build(twice)
    leak = tmp_path / "leak.yaml"
    leak.write_text(
        yaml.safe_dump(
            {
                "dataset_id": "x",
                "version": "1",
                "cli": "lab",
                "splits": {
                    "dev": [{"task": "tea-card", "family": "tea"}],
                    "selection": [{"task": "tea-menu", "family": "tea"}],
                    "sealed": [],
                },
            }
        )  # fmt: skip
    )
    built: tuple[str, str, Any, Any] = lab_dataset.build(leak)
    with pytest.raises(DatasetError, match="family leak"):
        write_dataset(*built)
