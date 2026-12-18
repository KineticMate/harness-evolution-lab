import os
from pathlib import Path

from hel import demo
from hel.cli import main


def test_readme_demo(monkeypatch, capsys):
    monkeypatch.setenv("HEL_ROOT", str(Path(__file__).resolve().parents[1]))
    assert main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "17/20" in out and "NO_CHANGE" in out
    assert main(["demo", "tickets"]) == 0
    out = capsys.readouterr().out
    assert "HTTP 202" in out and "REJECTED" in out
    assert "HTTP 504" in out and "ESCALATED" in out


def test_demo_uses_bundled_evidence_outside_a_checkout(monkeypatch, capsys, tmp_path):
    archive = Path(__file__).resolve().parents[1] / "docs/research/p23"
    monkeypatch.setenv("HEL_ROOT", str(tmp_path))
    monkeypatch.setattr(demo, "bundled_data_path", lambda: archive)

    assert main(["demo"]) == 0
    assert "Selected   G2" in capsys.readouterr().out
    assert main(["demo", "tickets"]) == 0
    assert "HTTP 504" in capsys.readouterr().out
    assert Path(os.environ["HEL_ROOT"]) == tmp_path


def test_demo_requires_evidence(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("HEL_ROOT", str(tmp_path))
    assert main(["demo"]) == 2
    assert "evidence is unavailable" in capsys.readouterr().err
    (tmp_path / "docs/research/p23").mkdir(parents=True)
    assert main(["demo"]) == 2
    assert "check failed" in capsys.readouterr().err
