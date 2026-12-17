"""Cross-component replay must reject modified conclusions and partial evidence."""

import json
from pathlib import Path

import pytest

from hel.cli import main
from hel.core.util import read_json, write_json
from hel.runtime.operations import demo
from hel.runtime.trace import digest


def test_runtime_demo_from_empty_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "SLACK_SIGNING_SECRET"):
        monkeypatch.delenv(name, raising=False)
    assert main(["runtime", "demo", "run"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["external_deliveries"] == report["provider_calls"] == 0
    assert report["workflow_gate"]["decision"] == "NO_CHANGE"
    assert main(["runtime", "audit-demo", "run"]) == 0
    assert json.loads(capsys.readouterr().out) == report
    assert main(["runtime", "demo", "run"]) == 2
    assert demo.audit(Path("run")) == report
    (Path("run") / "health.json").write_text("PRIVATE_RAW_MESSAGE")
    assert main(["runtime", "audit-demo", "run"]) == 2
    captured = capsys.readouterr()
    assert "PRIVATE_RAW_MESSAGE" not in captured.err + captured.out


@pytest.mark.parametrize("filename", demo.FILES)
def test_audit_rejects_resealed_report(tmp_path: Path, filename: str) -> None:
    path = tmp_path / "evidence"
    demo.run(path)
    report = read_json(path / filename)
    report.pop("sha256", None)
    report["decision"] = "PROMOTE"
    report["sha256"] = digest(report)
    write_json(path / filename, report)
    write_json(path / "index.json", demo._manifest(path))
    with pytest.raises(ValueError):
        demo.audit(path)


def test_partial_demo_never_publishes_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> None:
        raise ValueError("fixture interrupted")

    monkeypatch.setattr(demo.health, "run_study", fail)
    directory = tmp_path / "proof"
    with pytest.raises(ValueError, match="fixture interrupted"):
        demo.run(directory)
    assert not (directory / "index.json").exists()
    assert main(["runtime", "audit-demo", str(directory)]) == 2


def test_mixed_baselines_fail_even_if_components_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "proof"
    demo.run(path)
    changes = read_json(path / "improvement.json")
    changes["baseline_evidence_sha256"] = "f" * 64
    write_json(path / "improvement.json", changes)
    write_json(path / "index.json", demo._manifest(path))
    monkeypatch.setattr(demo.improvement, "replay_study", lambda report: report)
    with pytest.raises(ValueError, match="different baseline"):
        demo.audit(path)


def test_shadow_cannot_call_runtime_tools_or_deliver_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hel.replay.gateway import ToolGateway
    from hel.runtime.service import LocalTaskService
    from hel.runtime.slack import OutboundStub

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("shadow evaluation tried to execute work")

    monkeypatch.setattr(ToolGateway, "call", forbidden)
    monkeypatch.setattr(LocalTaskService, "run", forbidden)
    monkeypatch.setattr(OutboundStub, "deliver", forbidden)
    result = demo.shadow.run_study()
    assert demo.shadow.replay_study(result) == result


def test_demo_offline_without_socket_or_child_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket
    import subprocess

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("demo tried to reach a network or child process")

    monkeypatch.setattr(socket.socket, "connect", unexpected)
    monkeypatch.setattr(socket, "getaddrinfo", unexpected)
    monkeypatch.setattr(subprocess, "Popen", unexpected)
    report = demo.run(tmp_path / "proof")
    assert report == demo.audit(tmp_path / "proof")
