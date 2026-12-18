"""The public ``hel init`` entry point must not overwrite a user's files."""

from __future__ import annotations

from pathlib import Path

from hel.cli import main
from hel.core.lab import is_lab


def test_init_creates_a_lab_and_prints_a_next_command(tmp_path: Path, capsys) -> None:
    destination = tmp_path / "new-lab"

    assert main(["init", str(destination)]) == 0

    output = capsys.readouterr().out
    assert is_lab(destination)
    assert f"Initialized HEL lab at {destination}" in output
    assert f"cd {destination} && hel eval smoke" in output


def test_init_default_is_the_current_directory(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)

    assert main(["init"]) == 0

    assert is_lab(tmp_path)
    assert "Initialized HEL lab" in capsys.readouterr().out


def test_init_does_not_overwrite_an_existing_lab(tmp_path: Path, capsys) -> None:
    destination = tmp_path / "lab"
    assert main(["init", str(destination)]) == 0
    marker = destination / "harnesses" / "orders-agent" / "harness.yaml"
    marker.write_text("my change\n")

    assert main(["init", str(destination)]) == 2

    assert marker.read_text() == "my change\n"
    assert "already a HEL lab" in capsys.readouterr().err


def test_init_does_not_touch_a_nonempty_directory(tmp_path: Path, capsys) -> None:
    destination = tmp_path / "notes"
    destination.mkdir()
    note = destination / "notes.txt"
    note.write_text("mine\n")

    assert main(["init", str(destination)]) == 2

    assert note.read_text() == "mine\n"
    assert "not empty" in capsys.readouterr().err


def test_init_refuses_file(tmp_path: Path, capsys) -> None:
    target = tmp_path / "existing"
    target.write_text("keep")
    assert main(["init", str(target)]) == 2
    assert target.read_text() == "keep"
    assert "not a directory" in capsys.readouterr().err


def test_init_quotes_next_command(tmp_path: Path, capsys) -> None:
    destination = tmp_path / "my lab"
    assert main(["init", str(destination)]) == 0
    assert f"cd '{destination}' && hel eval smoke" in capsys.readouterr().out
