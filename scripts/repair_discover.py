"""Run DEV-only diagnosis, synthesis and reversible admission for Product Search."""

from __future__ import annotations

import argparse
import os
from collections import Counter
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from hel.adapters.search.agent import SearchAdapter
from hel.adapters.search.policies import CONSTRAINTS, load_policies
from hel.adapters.search.text import tokenize
from hel.core.harness import load_harness
from hel.core.types import Task
from hel.core.util import read_json, sha256_file, write_json
from hel.evaluation.datasets import load_dataset
from hel.evolution.capability_gap import diagnose
from hel.evolution.induction import propose_rules
from hel.evolution.patcher import materialize
from hel.evolution.repair_verifier import verify_repair
from scripts.audit_p14b import require, verify_result
from scripts.p14b_actions import actions, vocabulary
from scripts.p14b_lab import CATALOG_DIR, REPO
from scripts.p14c_eval import Cache, execute
from scripts.run_p14b import CATALOG, DEV, digest

PAST = REPO / "docs/research/product-search/queries.json"
DISCOVERY_LIMIT = 8000


def training():
    dev = load_dataset("search-v1", "dev")
    require(
        dev.checksum == DEV and sha256_file(CATALOG_DIR / "catalog.json") == CATALOG,
        "fixture drift",
    )
    require(
        sha256_file(PAST) == read_json(PAST.with_name("protocol.json"))["challenge"],
        "changed past observations",
    )
    tasks = dev.tasks + [Task.model_validate(t) for t in read_json(PAST)]
    require(
        len(tasks) == len({t.id for t in tasks}) == 177
        and all(t.split == "dev" and not t.checks and not t.world for t in tasks),
        "invalid DEV population",
    )
    return replace(dev, tasks=tasks, checksum=digest([t.model_dump() for t in tasks]))


def evaluate_dev(h, dev):
    mem = Cache()
    result, pack, count = execute(h, dev.tasks, dev.fixture_dir, mem, [t.id for t in dev.tasks])
    require(count == len(dev.tasks) and pack is not None, "incomplete DEV sweep")
    products = {p["id"] for p in read_json(dev.fixture_dir / "catalog.json")}
    verify_result(result, dev.tasks, products)
    return list(mem.scored.values()), mem.spans, pack


def changed(parent, proposal):
    result = materialize(parent, proposal)
    require(result.ok, f"rejected edit {proposal.mechanism}: {result.errors}")
    return result.harness


def review(before, after):
    require([r.task for r in after] == [r.task for r in before], "task alignment")
    repairs = losses = forbidden = calls = 0
    families = set()
    for a, b in zip(before, after, strict=True):
        if not a.score.success and b.score.success:
            repairs += 1
            families.add(a.task.family_id)
        losses += int(a.score.success and not b.score.success)
        forbidden += len(
            (set(b.run.output.results) - set(a.run.output.results)) & set(a.task.forbidden)
        )
        calls += max(b.run.tool_calls - a.run.tool_calls, 0)
    return dict(
        repairs=repairs,
        losses=losses,
        repaired_families=len(families),
        new_forbidden=forbidden,
        extra_tool_calls=calls,
        success=sum(r.score.success for r in after),
        forbidden=sum(r.score.forbidden_hits for r in after),
    )


def discover(folder: Path):
    dev = training()
    parent = load_harness(REPO / "harnesses/search-agent")
    folder.mkdir(parents=True, exist_ok=False)
    physical = Counter()
    phase = "p2"
    original = SearchAdapter.run

    def meter(self, task, harness, *args, **kwargs):
        if sum(physical.values()) >= DISCOVERY_LIMIT:
            raise RuntimeError("Discovery budget exhausted")
        physical[phase] += 1
        return original(self, task, harness, *args, **kwargs)

    def finish(outcome):
        summary = dict(
            dev=dev.checksum,
            parent=parent.sha,
            tasks=len(dev.tasks),
            calls=dict(physical),
            result=outcome,
            usd=0,
        )
        write_json(folder / "discovery.json", summary)
        print(summary, flush=True)
        return summary

    with (
        patch.dict(os.environ, HEL_ARTIFACTS=str(folder.resolve() / "store")),
        patch.object(SearchAdapter, "run", meter),
    ):
        before, spans, pack = evaluate_dev(parent, dev)
        legacy = actions(parent, vocabulary(pack), set())
        measured = {}
        controls = {}
        for name, proposal in legacy.items():
            runs, _, _ = evaluate_dev(changed(parent, proposal), dev)
            measured[name] = runs
            controls[name] = review(before, runs)
        diagnosis = diagnose(before, spans, measured)
        write_json(folder / "diagnosis.json", diagnosis)
        write_json(folder / "legacy.json", controls)
        require(physical["p2"] == len(dev.tasks) * (1 + len(legacy)), "sweep counter drift")
        print("P2", len(legacy), diagnosis["target"], diagnosis["target_stage_counts"], flush=True)

        phase = "p3"
        terms = {w for p in read_json(CATALOG_DIR / "catalog.json") for w in tokenize(p["title"])}
        markers, proposals = propose_rules(parent, before, diagnosis, terms)
        trials = []
        eligible = []
        target = set(diagnosis["repair_ids"])
        for proposal in proposals:
            h = changed(parent, proposal)
            after, _, _ = evaluate_dev(h, dev)
            result = review(before, after)
            solved = [r.task for r in after if r.task.id in target and r.score.success]
            result["target_repaired"] = len(solved)
            result["target_families"] = len({t.family_id for t in solved})
            rule = load_policies(h).constraints.span_rule
            trials.append(dict(sha=h.sha, rule=rule.model_dump(), **result))
            if result["target_families"] >= 2 and not (
                result["losses"] or result["new_forbidden"] or result["extra_tool_calls"]
            ):
                rank = (
                    -result["target_repaired"],
                    -result["success"],
                    result["forbidden"],
                    rule.width,
                    not rule.protect_shared,
                )
                eligible.append((rank, h, proposal))
        write_json(folder / "synthesis.json", dict(markers=markers, trials=trials))
        print("P3", markers, len(trials), len(eligible), flush=True)
        if not eligible:
            return finish("ABSTAIN")
        _, candidate, proposal = min(eligible, key=lambda item: item[0])
        write_json(folder / "proposal.json", proposal.model_dump())

        phase = "p4"
        verdict = verify_repair(
            parent, candidate, dev.tasks, dev.fixture_dir, folder / "verification"
        )
        require(physical["p4"] == verdict["calls"], "verification counter drift")
        if not verdict["accepted"]:
            return finish("REJECT")
        require(
            verdict["rollback"]["outputs_match"] and verdict["rollback"]["files_match"],
            "incomplete rollback",
        )
        repaired = set(verdict["paired"]["repaired_task_ids"]) & target
        require(
            len({t.family_id for t in dev.tasks if t.id in repaired}) >= 2,
            "insufficient replicated target repairs",
        )
        (folder / "accepted.yaml").write_text(candidate.read(CONSTRAINTS))
        return finish("ACCEPT_FOR_OFFLINE_COMPARISON")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    discover(cli.parse_args().out)
