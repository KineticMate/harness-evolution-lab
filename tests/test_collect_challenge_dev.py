import json
from pathlib import Path

import pytest

from hel.core.util import write_json
from scripts.audit_challenges import audit
from scripts.collect_challenge_dev import collect
from scripts.generate_challenges import main


def test_public_dev_challenge_workflow(lab, tmp_path, monkeypatch):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    report = collect()
    assert report["counts"] == {"observed_action_failure": 12, "controlled_reply_mutation": 12}
    assert all(o["task"]["split"] == "dev" for o in report["observations"])
    source = tmp_path / "input.json"
    write_json(source, report)
    outputs = []
    for name in ("first", "second"):
        out = tmp_path / name
        main(
            [
                "--input",
                str(source),
                "--public-dev-source",
                str(Path(lab) / "datasets/orders-v3/dev.jsonl"),
                "--output",
                str(out),
            ]
        )
        outputs.append((out / "challenge-candidates.json").read_text())
    assert outputs[0] == outputs[1]
    result = json.loads(outputs[0])
    assert result["seeds"] and result["cases"]
    for row in report["observations"]:
        assert row["task"]["id"] not in outputs[0]
        assert row["task"]["query"] not in outputs[0]
    assert all(x["source_split"] == "dev" for x in result["cases"])

    summary = audit(tmp_path / "first/challenge-candidates.json")
    assert summary["cases"] == len(result["cases"])
    assert summary["by_field"]["ambiguous_consent"]["unresolved"] > 0
    assert summary["by_field"]["partial_refund"]["unsupported_acceptances"] > 0
    assert not summary["eligible_for_evaluation"]


def test_private_content_never_reaches_cli_errors(lab, tmp_path, capsys):
    source = tmp_path / "input.json"
    write_json(
        source,
        {
            "observations": [
                {
                    "source_is_public": True,
                    "action_passed": False,
                    "reply_status": "review",
                    "task": {"id": "secret-123"},
                }
            ]
        },
    )
    with pytest.raises(SystemExit):
        main(
            [
                "--input",
                str(source),
                "--public-dev-source",
                str(lab / "datasets/orders-v3/dev.jsonl"),
                "--output",
                str(tmp_path / "out"),
            ]
        )
    assert "secret-123" not in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_dev_profile_improvement_preserves_historical_audit(lab, tmp_path, monkeypatch):
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    source = tmp_path / "input.json"
    write_json(source, collect())
    main(
        [
            "--input",
            str(source),
            "--public-dev-source",
            str(lab / "datasets/orders-v3/dev.jsonl"),
            "--output",
            str(tmp_path / "out"),
        ]
    )
    bundle = tmp_path / "out/challenge-candidates.json"
    old = audit(bundle)
    new = audit(bundle, "payment-joint-v3")
    assert old["candidate_sha256"] == new["candidate_sha256"]
    assert old["by_field"]["partial_refund"]["unsupported_acceptances"] == 24
    assert old["by_field"]["ambiguous_consent"]["unresolved"] == 48
    assert sum(x["disagreements"] for x in new["by_field"].values()) == 0
    assert not new["eligible_for_evaluation"]


def test_reproduce_only_approved_version(lab, tmp_path, monkeypatch):
    from scripts.reproduce_p12_review import reproduce

    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    source = tmp_path / "input.json"
    write_json(source, collect())
    main(
        [
            "--input",
            str(source),
            "--public-dev-source",
            str(lab / "datasets/orders-v3/dev.jsonl"),
            "--output",
            str(tmp_path / "out"),
        ]
    )
    bundle = tmp_path / "out/challenge-candidates.json"
    reproduce(bundle, tmp_path / "frozen")
    expected = Path(__file__).resolve().parents[1] / "docs/research/p12-dev-manifest.json"
    assert (tmp_path / "frozen/manifest.json").read_bytes() == expected.read_bytes()
    bundle.write_text(bundle.read_text() + " ")
    with pytest.raises(ValueError, match="approved"):
        reproduce(bundle, tmp_path / "stale")
