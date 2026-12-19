# ruff: noqa: E402
"""Freeze the P9 family-gate checkpoints as portable harness-file records.

This is a study-only recovery utility.  It never writes into ``hel/``,
``scripts/`` or the public study.  ``--mode replay`` recovers the archived
snapshots; ``--mode rerun`` first executes the pinned, offline family study in
``artifacts/external/training`` and rejects it unless both public P9 locks
match.  In either case the output is exactly ``sha -> {relative file: text}``.

The archive establishes reproducibility of the recorded configuration and
deterministic local rankings.  It does not authenticate the original run's
chronology.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hel.core.harness import compute_sha, load_harness
from hel.core.util import read_json, read_jsonl
from hel.studies.gear_offline import HARNESS
from scripts.audit_p14b import require, verify_result
from scripts.p14b_eval import evaluate
from scripts.run_families import fresh, protocol
from scripts.run_p14b import digest

REPO = ROOT
PUBLIC_LOCK = REPO / "docs/research/product-families/locked.json"
PUBLIC_GATE = REPO / "docs/research/product-families/gate.json"
PUBLIC_GRADES = REPO / "docs/research/product-families/gate-grades.jsonl"
DEFAULT_OUTPUT = REPO / "artifacts/external/frozen.json"
DEFAULT_TRAINING = REPO / "artifacts/external/training"


def target_shas(lock: list[dict], gate: dict) -> list[str]:
    """P9 raw, approved, and installed-reference identities in study order."""
    ordered = []
    for row, decision in zip(lock, gate["decisions"], strict=True):
        require(row["sha"] == decision["raw"], "public raw lock mismatch")
        ordered.extend((decision["raw"], decision["selected"], decision["reference"]))
    return list(dict.fromkeys(ordered))


def verify_locks(study: Path, expected_lock: list[dict], expected_gate: dict) -> None:
    require(
        read_json(study / "locked.json") == expected_lock, "P9 raw lock differs from public record"
    )
    actual_gate = read_json(study / "gate.json")
    require(actual_gate["decisions"] == expected_gate["decisions"], "P9 gate decisions differ")


def find_snapshots(study: Path, shas: list[str]) -> dict[str, Path]:
    found: dict[str, Path] = {}
    wanted = set(shas)
    for path in study.glob("**/store/harnesses/*"):
        if path.is_dir() and path.name in wanted:
            harness = load_harness(path)
            require(harness.sha == path.name, f"snapshot directory has invalid identity: {path}")
            previous = found.setdefault(harness.sha, path)
            require(load_harness(previous).files == harness.files, "same SHA has different files")
    # The two G0 identities predate the per-trial snapshot directory.  They are
    # still source-pinned, installed fixtures, rather than inferred edits.
    baselines = {
        load_harness(REPO / HARNESS).sha: REPO / HARNESS,
        load_harness(REPO / "harnesses/search-agent").sha: REPO / "harnesses/search-agent",
    }
    for sha in wanted - set(found):
        if sha in baselines:
            found[sha] = baselines[sha]
    missing = wanted - set(found)
    require(not missing, "missing archived P9 snapshots: " + ", ".join(sorted(missing)))
    return found


def regrade(harnesses: dict[str, object], expected: list[dict]) -> None:
    """Recompute the gate anchors and require byte-for-byte recorded results."""
    dev, panel, products, _, _ = protocol()
    expected_by_sha = {row["sha"]: row for row in expected}
    require(len(expected_by_sha) == len(expected), "gate archive is unexpectedly duplicated")
    for sha, harness in harnesses.items():
        block, _ = evaluate(harness, dev.tasks + panel, REPO / "datasets/search-v1", feedback=False)
        verify_result(block, dev.tasks + panel, products)
        actual = {
            key: block[key] for key in ("rankings", "scores", "forbidden_hits", "rankings_sha256")
        }
        recorded = {key: expected_by_sha[sha][key] for key in actual}
        require(actual == recorded, f"gate regrade differs for {sha}")
    # Keep the exposed fresh task schema pinned too; do not evaluate it here.
    fresh(dev, panel, protocol()[-1])


def rerun(training: Path, gear: Path) -> None:
    require(not training.exists(), f"refusing to overwrite existing training output: {training}")
    require(gear.is_dir(), f"pinned GEAR checkout is unavailable: {gear}")
    pin = digest(protocol()[-1])
    command = [
        sys.executable,
        "-m",
        "scripts.run_families",
        "--gear",
        str(gear),
        "--out",
        str(training),
        "--pin",
        pin,
    ]
    subprocess.run(command, cwd=REPO, check=True)
    subprocess.run(
        [sys.executable, "-m", "scripts.run_families", "--audit", str(training)],
        cwd=REPO,
        check=True,
    )


def freeze(*, source: Path, output: Path) -> None:
    lock = read_json(PUBLIC_LOCK)
    gate = read_json(PUBLIC_GATE)
    expected = read_jsonl(PUBLIC_GRADES)
    shas = target_shas(lock, gate)
    verify_locks(source, lock, gate)
    snapshots = find_snapshots(source, shas)
    harnesses = {sha: load_harness(snapshots[sha]) for sha in shas}
    for sha, harness in harnesses.items():
        require(compute_sha(harness.files) == sha, f"compute_sha failed for {sha}")
    regrade(harnesses, expected)
    output.parent.mkdir(parents=True, exist_ok=True)
    require(not output.exists(), f"refusing to overwrite existing frozen record: {output}")
    output.write_text(
        json.dumps({sha: harnesses[sha].files for sha in shas}, indent=2, sort_keys=True) + "\n"
    )
    print(f"frozen {len(harnesses)} unique harnesses from 120 P9 checkpoints: {output}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("replay", "rerun"), default="replay")
    parser.add_argument(
        "--archive", type=Path, help="archived family-study directory for --mode replay"
    )
    parser.add_argument("--gear", type=Path, help="pinned GEAR checkout for --mode rerun")
    parser.add_argument("--training", type=Path, default=DEFAULT_TRAINING)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if args.mode == "rerun":
        if args.gear is None:
            parser.error("--mode rerun requires --gear")
        rerun(args.training.resolve(), args.gear.resolve())
        source = args.training.resolve()
    else:
        if args.archive is None:
            parser.error("--mode replay requires --archive")
        source = args.archive.resolve()
    freeze(source=source, output=args.output.resolve())


if __name__ == "__main__":
    main()
