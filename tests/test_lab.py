"""Seeding the example lab, which lets `uvx ... hel-mcp --root DIR` work without a clone."""

from __future__ import annotations

from pathlib import Path

from hel.core.lab import BASELINES, LAB_DIRS, bundled_lab, is_lab, seed_lab


def test_checkout_is_the_bundled_lab() -> None:
    source = bundled_lab()
    assert source is not None
    lab, baselines = source
    assert (lab / "control" / "release_gate.yaml").is_file()
    assert all((baselines / name / "harness.yaml").is_file() for name in BASELINES)


def test_missing_root_is_seeded(tmp_path: Path) -> None:
    root = tmp_path / "lab"
    assert seed_lab(root)
    assert is_lab(root)
    source = bundled_lab()
    assert source is not None
    gate = "control/release_gate.yaml"
    assert (root / gate).read_bytes() == (source[0] / gate).read_bytes()
    assert (root / "harnesses" / "orders-agent" / "harness.yaml").is_file()
    for name in BASELINES:
        assert (root / "baselines" / name / "harness.yaml").is_file()


def test_empty_root_is_seeded(tmp_path: Path) -> None:
    assert seed_lab(tmp_path)
    assert is_lab(tmp_path)


def test_existing_lab_is_left_alone(tmp_path: Path) -> None:
    seed_lab(tmp_path)
    marker = tmp_path / "harnesses" / "orders-agent" / "harness.yaml"
    marker.write_text("edited\n")
    assert not seed_lab(tmp_path)
    assert marker.read_text() == "edited\n"


def test_non_empty_directory_is_not_touched(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("mine\n")
    assert not seed_lab(tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["notes.txt"]
    assert not any((tmp_path / d).exists() for d in LAB_DIRS)
