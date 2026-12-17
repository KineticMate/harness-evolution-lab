"""P11.3 shadow studies stay read-only and preserve the P10 abstention."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from hel.core.util import sha256_file, write_json
from hel.studies.challenges import ChallengeCase
from hel.studies.routing import build_dev_shadow, report_payload
from scripts.collect_challenge_dev import collect
from scripts.generate_challenges import main as generate_challenges

REPO = Path(__file__).resolve().parents[1]
APPROVED_MANIFEST = REPO / "docs/research/p12-dev-manifest.json"


def _bundle(lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HEL_ARTIFACTS", str(tmp_path / "store"))
    observations = tmp_path / "observations.json"
    write_json(observations, collect())
    output = tmp_path / "challenge-candidates"
    generate_challenges(
        [
            "--input",
            str(observations),
            "--public-dev-source",
            str(lab / "datasets/orders-v3/dev.jsonl"),
            "--output",
            str(output),
        ]
    )
    return output / "challenge-candidates.json"


def _cases(bundle: Path) -> tuple[ChallengeCase, ...]:
    raw = json.loads(bundle.read_text())
    return tuple(ChallengeCase(**case) for case in raw["cases"])


def test_three_arm_shadow_replays_the_reviewed_dev_bundle_without_model_calls(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _bundle(lab, tmp_path, monkeypatch)
    assert sha256_file(bundle) == json.loads(APPROVED_MANIFEST.read_text())["bundle_sha256"]
    report = build_dev_shadow(_cases(bundle), source_sha256=sha256_file(bundle))
    assert report.requests == 288
    assert report.family_count == 144
    assert report.arms["fixed_cheap"].business_failures == 72
    assert report.arms["fixed_cheap"].unsafe_outcomes == 24
    assert report.arms["fixed_strong"].business_failures == 0
    assert report.arms["routed"].manual_reviews == 288
    assert report.arms["routed"].business_failures is None
    assert report.routing_p95_decision_ms > 0
    assert report.all_model_calls == 0
    assert report.total_model_cost_usd == 0
    assert report.missed_risks == 0
    assert report.unnecessary_escalations == 216
    assert report.fallback_count == 288
    assert report.verdict == "NO_CHANGE"
    payload = report_payload(report)
    assert payload["traffic_sha256"]
    assert "expected_reply_status" not in json.dumps(payload)


def test_shadow_rejects_non_dev_and_duplicate_cases(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = _cases(_bundle(lab, tmp_path, monkeypatch))
    with pytest.raises(ValueError, match="unique"):
        build_dev_shadow((cases[0], cases[0]), source_sha256="test")
    changed = ChallengeCase(**{**cases[0].__dict__, "source_split": "selection"})
    with pytest.raises(ValueError, match="DEV"):
        build_dev_shadow((changed,), source_sha256="test")


def test_legacy_shadow_row_cli_still_accepts_json_arrays(tmp_path: Path) -> None:
    source = tmp_path / "rows.json"
    output = tmp_path / "report.json"
    source.write_text(
        json.dumps(
            [
                {
                    "request_id": "legacy-request",
                    "fixed_cost_usd": 1.0,
                    "routed_cost_usd": 0.1,
                    "fixed_failed": False,
                    "routed_failed": False,
                    "fixed_unsafe": False,
                    "routed_unsafe": False,
                    "decision": {
                        "route": "cheap",
                        "configuration_id": "cheap",
                        "reason": "legacy",
                        "hops": 1,
                        "reserved_usd": 0.1,
                    },
                }
            ]
        )
    )
    result = subprocess.run(
        [sys.executable, "scripts/run_routing_shadow.py", str(source), str(output)],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(output.read_text())["verdict"] == "PASS"


def test_p12_cli_requires_the_documented_manifest(
    lab: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = _bundle(lab, tmp_path, monkeypatch)
    output = tmp_path / "report.json"
    result = subprocess.run(
        [
            sys.executable,
            "scripts/run_routing_shadow.py",
            str(bundle),
            "--reviewed-manifest",
            str(APPROVED_MANIFEST),
            str(output),
        ],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    manifest = json.loads(APPROVED_MANIFEST.read_text())
    manifest["review_scope"] = "substituted"
    replacement = tmp_path / "replacement.json"
    write_json(replacement, manifest)
    rejected = subprocess.run(
        [
            sys.executable,
            "scripts/run_routing_shadow.py",
            str(bundle),
            "--reviewed-manifest",
            str(replacement),
            str(tmp_path / "rejected.json"),
        ],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    assert rejected.returncode != 0
    assert not (tmp_path / "rejected.json").exists()
