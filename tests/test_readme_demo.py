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


def test_readme_repair_follows_a_selected_trace(tmp_path):
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "examples/repair_order.py"],
        env={**os.environ, "HEL_ROOT": str(root), "HEL_ARTIFACTS": str(tmp_path)},
        cwd=root,
        text=True,
        capture_output=True,
        check=True,
    )
    out = " ".join(result.stdout.split())
    assert "missing_write Before cancel_order 2/3" in out
    assert "Replay 0 live calls" in out
    assert "Selected refund_after_cancel (5 proposals)" in out
    assert "Fork cancel_order -> refund_payment 3/3" in out
    assert "SELECTION +14.3 pp on 105 tasks in 35 families" in out
    assert "Paired 15 wins, 0 losses, 90 ties" in out
    assert not (tmp_path / "releases").exists()
