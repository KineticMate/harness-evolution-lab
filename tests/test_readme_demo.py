from pathlib import Path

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


def test_demo_requires_evidence(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("HEL_ROOT", str(tmp_path))
    assert main(["demo"]) == 2
    assert "repository root" in capsys.readouterr().err
    (tmp_path / "docs/research/p23").mkdir(parents=True)
    assert main(["demo"]) == 2
    assert "check failed" in capsys.readouterr().err
