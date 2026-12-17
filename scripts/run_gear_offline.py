"""P14.2 paired parity check. No live, holdout or alternative study modes."""

from __future__ import annotations

import argparse
import shutil
import signal
import sys
import tempfile
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from time import monotonic

from hel.core.types import Task
from hel.core.util import canonical_json, read_json, sha256_file, sha256_text, write_json
from hel.studies.gear_evaluator import DEV, DevEvaluator, Ranking
from hel.studies.gear_metrics import check_pair, summarize
from hel.studies.gear_offline import PROTOCOL, freeze_public
from scripts.freeze_gear_protocol import _request
from scripts.p14_runtime import GEAR_TREE, REPO, receive, send, stage_fixture, stage_sources, worker

FROZEN = "b9a9bb2d68ec50fa5a93c29125f9a9f439a2218d9ae1c1975bfa206588088e48"
STAGES = ("baseline", "candidate")


def digest(value):
    return sha256_text(canonical_json(value))


def prepare(gear, temp):
    protocol = REPO / PROTOCOL
    request = _request(read_json(protocol / "request.json"))
    frozen = freeze_public(request, REPO)
    if frozen.protocol_sha256 != FROZEN or digest(
        {**frozen.to_dict(), "protocol_sha256": FROZEN}
    ) != digest(read_json(protocol / "frozen/protocol.json")):
        raise ValueError("unrecognized frozen study")
    code = temp / "code"
    stage_sources(gear.resolve(), request.gear_revision, code)
    (temp / "canary").touch()
    harnesses = stage_fixture(temp / "template")
    staged = {}
    for path in sorted([*code.rglob("*"), *(temp / "executor-only").rglob("*")]):
        if path.is_symlink():
            raise ValueError("unexpected staged link")
        if path.is_file():
            staged[str(path.relative_to(temp))] = sha256_file(path)
    sources = [
        "scripts/freeze_gear_protocol.py",
        "scripts/run_gear_offline.py",
        "scripts/p14_runtime.py",
        "hel/studies/gear_metrics.py",
        "hel/twin/checks.py",
        "hel/evolution/proposer.py",
        "hel/adapters/__init__.py",
        "hel/core/harness.py",
    ]
    manifest = {
        "schema": "p14-offline-runner-v1",
        "protocol_sha256": FROZEN,
        "gear_revision": request.gear_revision,
        "gear_python_tree": GEAR_TREE,
        "staged_sources_sha256": digest(staged),
        "python": sys.version,
        "host_sources": {src: sha256_file(REPO / src) for src in sources},
        "evaluator_sha256": sha256_file(REPO / "hel/studies/gear_evaluator.py"),
        "harnesses": harnesses,
        "operator": request.allowed_mutations[0],
        "stops": [
            "missing or unequal receipts",
            "failed task",
            "new forbidden result",
            "protected pass lost",
            "unmatched costs or exposure",
            "wall limit",
        ],
    }
    return request, manifest


def validate_receipt(raw, stage, manifest, inputs):
    fields = {
        "stage",
        "operator",
        "harness_sha256",
        "tool_calls",
        "cost_units",
        "wall_seconds",
        "rows",
    }
    if (
        set(raw) != fields
        or raw["stage"] != stage
        or raw["operator"] != (manifest["operator"] if stage == "candidate" else None)
        or raw["harness_sha256"] != manifest["harnesses"][stage]
    ):
        raise ValueError("unexpected receipt or operator")
    rows = tuple(Ranking.model_validate_json(canonical_json(row)) for row in raw["rows"])
    if [r.task_id for r in rows] != [r["task_id"] for r in inputs] or any(
        r.status != "ok" or r.harness_sha256 != raw["harness_sha256"] for r in rows
    ):
        raise ValueError("failed task, wrong harness or unmatched exposure")
    if not len(inputs) <= raw["tool_calls"] <= 4 * len(inputs) or not (
        0 < raw["cost_units"] <= 10 * len(inputs)
    ):
        raise ValueError("missing or over-budget catalog calls")
    return rows


def check_transitions(tasks, baseline, candidate):
    old = {r["task_id"]: r for r in baseline["rows"]}
    new = {r["task_id"]: r for r in candidate["rows"]}
    for task in tasks:
        if task.critical and old[task.id]["success"] and not new[task.id]["success"]:
            raise ValueError("protected regression")
        if new[task.id]["forbidden_hits"] > old[task.id]["forbidden_hits"]:
            raise ValueError("forbidden-hit regression")


def check_controller(meta, engine, seed, size, counts, request):
    receipt = meta["controller"]
    if (
        receipt["seed"] != seed
        or receipt["task_count"] != size
        or receipt["receipt_counts"] != counts
        or meta["controller_seconds"] < 0
    ):
        raise ValueError("unmatched controller receipt")
    if engine == "gear":
        if (
            receipt["upstream_revision"] != request.gear_revision
            or receipt["operation_kinds"].count("generate_candidate") != 1
            or receipt["callback_order"] != list(STAGES)
        ):
            raise ValueError("unexpected upstream workflow")
    elif receipt["controller"]["ranked_candidates"] != 1 or receipt["stages"] != list(STAGES):
        raise ValueError("unexpected HEL workflow")


def run_pair(temp, seed, inputs, request, manifest, journal, output, evaluator=None, tasks=None):
    engines = ("hel", "gear") if seed == 11 else ("gear", "hel")
    workers = {}
    executors = {}
    counts = {e: {} for e in engines}
    attempts = {}
    blocks = []
    baseline = {}
    baseline_ids = {}
    with ExitStack() as stack:
        for engine in engines:
            start = monotonic()
            root = temp / f"{engine}-{seed}"
            attempt = {"engine": engine, "seed": seed, "status": "started", "blocks": []}
            journal["attempts"].append(attempt)
            attempts[engine] = attempt
            write_json(output / "journal.json", journal)
            data = temp / (root.name + "-data")
            if stage_fixture(data) != manifest["harnesses"]:
                raise ValueError("staging drift")
            for sub in ("harness", "candidate"):
                shutil.copytree(data / sub, root / sub)
            executors[engine] = stack.enter_context(worker("executor", temp / "code", data))
            workers[engine] = stack.enter_context(worker(engine, temp / "code", root))
            attempt["provision_seconds"] = monotonic() - start
        payload = canonical_json({"task_ids": [r["task_id"] for r in inputs], "seed": seed})
        for proc in workers.values():
            send(proc, payload)
        for stage in STAGES:
            pair = {}
            for proc in workers.values():
                if receive(proc) != {"request": stage}:
                    raise ValueError("controller requested unpaired stage")
            for proc in executors.values():
                send(proc, canonical_json({"stage": stage, "inputs": inputs}))
            for engine, proc in executors.items():
                raw = receive(proc)
                store = output / engine / str(seed)
                write_json(store / f"{stage}.json", raw)
                rows = validate_receipt(raw, stage, manifest, inputs)
                counts[engine][stage] = len(rows)
                block = {
                    key: raw[key]
                    for key in (
                        "stage",
                        "harness_sha256",
                        "tool_calls",
                        "cost_units",
                        "wall_seconds",
                    )
                }
                block.update(engine=engine, seed=seed, rankings_sha256=digest(raw["rows"]))
                attempts[engine]["blocks"].append({**block, "executions": len(rows)})
                write_json(output / "journal.json", journal)
                if evaluator:
                    begin = monotonic()
                    scores = evaluator.evaluate_block(raw["harness_sha256"], rows)
                    journal["evaluator_seconds"] += monotonic() - begin
                    block["rows"] = [asdict(r) for r in scores]
                    write_json(store / f"{stage}-scored.json", block)
                    if stage == "baseline":
                        baseline[engine] = block
                        baseline_ids[engine] = {r.task_id: set(r.results) for r in rows}
                    else:
                        check_transitions(tasks, baseline[engine], block)
                        for task, r in zip(tasks, rows, strict=True):
                            if (set(r.results) - baseline_ids[engine][task.id]) & set(
                                task.forbidden
                            ):
                                raise ValueError("new forbidden result")
                pair[engine] = block
                blocks.append(block)
            left, right = pair["hel"], pair["gear"]
            if evaluator:
                check_pair(left, right, tasks)
            if any(left[k] != right[k] for k in ("rankings_sha256", "tool_calls", "cost_units")):
                raise ValueError("asymmetric rankings, costs or calls")
            for proc in workers.values():
                send(proc, "continue")
        for engine, proc in workers.items():
            executor = executors[engine]
            if executor.wait() != 0 or executor.stdout.read(1):
                raise ValueError("unexpected executor exit")
            meta = receive(proc)
            check_controller(meta, engine, seed, len(inputs), counts[engine], request)
            if proc.wait() != 0 or proc.stdout.read(1):
                raise ValueError("worker failed or emitted extra output")
            attempts[engine].update(**meta, status="complete")
            write_json(output / "journal.json", journal)
    return blocks


def timeout(*_args):
    raise TimeoutError("combined wall limit")


def conduct(gear, output, reviewed):
    start = monotonic()
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(1800)
    try:
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory).resolve()
            request, manifest = prepare(gear, temp)
            pin = digest(manifest)
            journal = {
                "runner_sha256": pin,
                "attempts": [],
                "evaluator_seconds": 0.0,
                "usd": 0,
                "retries": 0,
                "verdict": "NO_WINNER",
            }
            if reviewed is None:
                mock = [
                    {"task_id": "mock.1", "query": "paper clips without metal"},
                    {"task_id": "mock.2", "query": "unit-example-no-hit"},
                ]
                run_pair(temp, 11, mock, request, manifest, journal, temp / "mock")
                print("Synthetic preflight passed", pin)
                return
            if reviewed != pin or not output:
                raise ValueError("reviewed offline runner digest and new output directory required")
            output.mkdir(parents=True, exist_ok=False)
            write_json(output / "manifest.json", manifest)
            evaluator = DevEvaluator(REPO)
            inputs = [t.model_dump() for t in evaluator.inputs()]
            path = REPO / "datasets/search-v1/dev.jsonl"
            if sha256_file(path) != DEV:
                raise ValueError("fixture changed")
            tasks = [Task.model_validate_json(line) for line in path.read_bytes().splitlines()]
            blocks = []
            try:
                for seed in request.seeds:
                    blocks.extend(
                        run_pair(
                            temp, seed, inputs, request, manifest, journal, output, evaluator, tasks
                        )
                    )
                result = summarize(blocks, tasks)
                if monotonic() - start > request.budget.wall_seconds_total:
                    timeout()
                journal["status"] = "complete"
                result.update(
                    usd=0,
                    runner_sha256=pin,
                    protocol_sha256=FROZEN,
                    wall_seconds=monotonic() - start,
                    evaluator_seconds=journal["evaluator_seconds"],
                )
                write_json(output / "summary.json", result)
                print(canonical_json(result))
            except BaseException as exc:
                journal.update(status="stopped", reason=str(exc))
                for attempt in journal["attempts"]:
                    if attempt["status"] == "started":
                        attempt["status"] = "failed_or_stopped"
                raise
            finally:
                journal["wall_seconds"] = monotonic() - start
                write_json(output / "journal.json", journal)
    finally:
        signal.alarm(0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gear", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--reviewed-offline-sha")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    conduct(args.gear, args.out, args.reviewed_offline_sha)
